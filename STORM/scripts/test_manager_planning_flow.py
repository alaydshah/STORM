"""Exercise manager plan repair/persistence without a model or Docker runtime."""

import ast
import copy
import json
import os
import re
from datetime import datetime
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config import DelegationPlan, SubAgentTask, WorkflowConfig
from core.delegation import build_file_proportional_delegation, validate_manager_delegation
from test_manager_delegation import plan, task


def message_event(content, *, source="agent", role="assistant"):
    text = json.dumps(content) if isinstance(content, dict) else content
    return SimpleNamespace(
        kind="MessageEvent", source=source,
        llm_message=SimpleNamespace(
            role=role, content=[SimpleNamespace(type="text", text=text)]),
    )


def load_manager():
    namespace = {"os": os, "json": json, "re": re, "datetime": datetime, "Path": Path,
                 "DelegationPlan": DelegationPlan, "SubAgentTask": SubAgentTask,
                 "validate_manager_delegation": validate_manager_delegation,
                 "build_file_proportional_delegation": build_file_proportional_delegation,
                 "extract_conversation_metrics": lambda c: {"cost": 0, "total_tokens": c.calls * 100},
                 "count_llm_iterations": len,
                 "load_optimization_subset": lambda repo: None,
                 "load_controlled_function_scope": lambda repo: None,
                 "fallback_delegation": Mock(side_effect=AssertionError("Unexpected fallback"))}
    utilities = ast.parse((ROOT / "core/utils.py").read_text())
    nodes = [n for n in utilities.body if isinstance(n, ast.FunctionDef)
             and n.name in {"build_delegation_prompt", "build_delegation_plan",
                            "sanitize_json_string", "parse_json_from_response",
                            "_assistant_response_texts", "extract_json_from_events"}]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "utils.py", "exec"), namespace)
    source = ast.parse((ROOT / "core/manager.py").read_text())
    manager = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "Manager")
    manager.body = [n for n in manager.body if isinstance(n, ast.FunctionDef)
                    and n.name in {"__init__", "scan_and_analyze", "delegate_tasks"}]
    exec(compile(ast.Module(body=[manager], type_ignores=[]), "manager.py", "exec"), namespace)
    return namespace["Manager"]


class Conversation:
    def __init__(self, proposals, initial=None):
        self.proposals = iter(proposals)
        self.state = SimpleNamespace(events=[
            message_event(event) if isinstance(event, dict) else copy.deepcopy(event)
            for event in initial or []
        ])
        self.calls = 0
        self.messages = []

    def send_message(self, message):
        self.messages.append(message)
        self.state.events.append(message_event(message, source="user", role="user"))

    def run(self):
        self.calls += 1
        response = next(self.proposals)
        if isinstance(response, Exception):
            raise response
        if response is not None:
            self.state.events.append(
                message_event(response) if isinstance(response, (dict, str))
                else copy.deepcopy(response))


class ManagerPlanningFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.scope = {"lib/shared.py": [f"f{i}" for i in range(8)]}
        self.proposal = plan([task(f"task-{i}", f"engineer_{i + 1}", "lib/shared.py", [f"f{i}"])
                              for i in reversed(range(8))], 8)

    def manager(self, conversation, *, subset=False, scope=True, workers=8,
                delegation_prompt="{fixed_worker_instruction} {assignment_rule}"):
        with patch.dict(os.environ, {}, clear=True):
            instance = load_manager()(None, None,
                SimpleNamespace(config=SimpleNamespace(repo_name="unseen-repo"),
                                get_work_dir=lambda: "/workspace/unseen"),
                WorkflowConfig(max_subagents=workers, max_rounds_chat=1,
                               output_dir=str(self.output)), Mock(),
                prompts={"task_delegation": delegation_prompt})
        instance.conversation = conversation
        instance.controlled_function_scope = {"functions_by_file": self.scope} if scope else None
        if subset:
            instance.optimization_subset_spec = instance.controlled_function_scope
            instance.controlled_function_scope = None
        instance.log = Mock()
        instance.save_events = Mock()
        return instance

    def test_bad_count_is_repaired_by_manager_and_original_partition_is_saved(self):
        invalid = plan([task("only", "engineer_1", "lib/shared.py", self.scope["lib/shared.py"])], 1)
        conversation = Conversation([invalid, self.proposal])
        manager = self.manager(conversation)
        result = manager.delegate_tasks()
        self.assertEqual(result.num_agents, 8)
        self.assertEqual(conversation.calls, 2)
        self.assertIn("must be exactly 8", conversation.messages[1])
        self.assertEqual(json.loads((self.output / "delegations.json").read_text()), self.proposal)
        audit = json.loads((self.output / "delegation_validation.json").read_text())
        self.assertEqual([entry["status"] for entry in audit["attempts"]], ["invalid", "valid"])
        self.assertEqual(audit["tokens"], 200)
        self.assertIn("Coverage checklist", conversation.messages[0])

    def test_file_proportional_skips_scan_and_plan_model_calls(self):
        conversation = Conversation([])
        manager = self.manager(conversation)
        manager.delegation_mode = "file_proportional"
        manager.scan_and_analyze()
        result = manager.delegate_tasks()
        self.assertEqual(result.num_agents, 8)
        self.assertEqual(conversation.calls, 0)
        self.assertEqual(conversation.messages, [])
        audit = json.loads((self.output / "delegation_validation.json").read_text())
        self.assertEqual(audit["planner"], "file_proportional")
        self.assertEqual(audit["status"], "validated")
        self.assertEqual(audit["tokens"], 0)
        self.assertEqual(audit["cost"], 0)
        self.assertEqual(json.loads((self.output / "delegations.json").read_text()),
                         build_file_proportional_delegation(self.scope, 8))

    def test_controlled_commit0_scope_defaults_to_file_proportional(self):
        manager_type = load_manager()
        manager_type.__init__.__globals__["load_controlled_function_scope"] = (
            lambda repo: {"functions_by_file": self.scope})
        task_module = SimpleNamespace(config=SimpleNamespace(repo_name="unseen-repo"),
                                      get_work_dir=lambda: "/workspace/unseen")
        config = WorkflowConfig(max_subagents=8, max_rounds_chat=2,
                                output_dir=str(self.output))
        with patch.dict(os.environ, {}, clear=True):
            manager = manager_type(None, None, task_module, config, Mock(),
                                   prompts={"assign_task": "test"})
        self.assertEqual(manager.delegation_mode, "file_proportional")
        with patch.dict(os.environ, {"STORM_DELEGATION_MODE": "manager"}, clear=True):
            manager = manager_type(None, None, task_module, config, Mock(),
                                   prompts={"assign_task": "test"})
        self.assertEqual(manager.delegation_mode, "manager")

    def test_manager_mode_scans_then_delegates_with_frozen_worker_count(self):
        conversation = Conversation([
            {"scan_sizing": {"recommended_agents": 4}},
            self.proposal,
        ])
        manager = self.manager(conversation)
        manager.task.get_scan_log_kwargs = lambda config: {}
        manager.task.build_analysis_from_state = lambda: (None, [])
        manager.delegation_mode = "manager"
        manager.scan_and_analyze()
        result = manager.delegate_tasks()
        self.assertEqual(conversation.calls, 2)
        self.assertEqual(result.num_agents, 8)
        self.assertEqual(manager.recommended_agents, 8)
        self.assertIn("exactly 8 engineers", conversation.messages[0])
        manager.output_logger.log_scan_start.assert_called_once()
        audit = json.loads((self.output / "delegation_validation.json").read_text())
        self.assertEqual(audit["planner"], "manager")
        self.assertEqual(audit["status"], "validated")
        self.assertEqual(json.loads((self.output / "delegations.json").read_text()),
                         self.proposal)

    def test_static_mode_requires_frozen_scope_at_initialization(self):
        with patch.dict(os.environ, {"STORM_DELEGATION_MODE": "file_proportional"}, clear=True):
            with self.assertRaisesRegex(ValueError, "requires a Commit0"):
                load_manager()(None, None,
                    SimpleNamespace(config=SimpleNamespace(repo_name="example")),
                    WorkflowConfig(max_subagents=2), Mock(), prompts={"x": "x"})

    def test_three_invalid_model_responses_fail_without_synthetic_plan(self):
        conversation = Conversation([{}, {}, {}])
        manager = self.manager(conversation)
        with self.assertRaisesRegex(RuntimeError, "after 3 attempts"):
            manager.delegate_tasks()
        self.assertEqual(conversation.calls, 3)
        self.assertFalse((self.output / "delegations.json").exists())
        audit = json.loads((self.output / "delegation_validation.json").read_text())
        self.assertEqual(audit["status"], "failed")
        self.assertEqual(len(audit["attempts"]), 3)
        manager.save_events.assert_called_once()

    def test_scan_plan_is_validated_and_preserved_without_another_call(self):
        conversation = Conversation([], initial=[message_event(self.proposal)])
        self.manager(conversation).delegate_tasks()
        self.assertEqual(conversation.calls, 0)
        self.assertEqual(json.loads((self.output / "delegations.json").read_text()), self.proposal)

    def test_prompt_json_template_without_assistant_plan_is_rejected(self):
        template = "Example plan format:\n" + json.dumps(self.proposal)
        conversation = Conversation([None, None, None], initial=[
            message_event(template, source="user", role="user")])
        prompt = ("{fixed_worker_instruction} {assignment_rule}\n"
                  + template.replace("{", "{{").replace("}", "}}"))
        manager = self.manager(conversation, delegation_prompt=prompt)
        with self.assertRaisesRegex(RuntimeError, "latest response"):
            manager.delegate_tasks()
        self.assertEqual(conversation.calls, 3)
        self.assertFalse((self.output / "delegations.json").exists())
        audit = json.loads((self.output / "delegation_validation.json").read_text())
        self.assertEqual(audit["status"], "failed")
        self.assertEqual(len(audit["attempts"]), 3)
        for attempt in audit["attempts"]:
            self.assertEqual(attempt["status"], "invalid")
            self.assertIsNone(attempt["plan"])
            self.assertIn("latest response", attempt["error"])

    def test_user_scan_template_does_not_override_valid_assistant_response(self):
        response = copy.deepcopy(self.proposal)
        response["delegation_plan"]["first_round"]["reasoning"] = "A new plan from the manager."
        conversation = Conversation([message_event(response)], initial=[
            message_event(self.proposal, source="user", role="user")])
        self.manager(conversation).delegate_tasks()
        self.assertEqual(conversation.calls, 1)
        self.assertEqual(json.loads((self.output / "delegations.json").read_text()), response)

    def test_stale_invalid_scan_plan_is_not_reused_after_empty_replies(self):
        invalid = plan([task("first", "engineer_1", "lib/shared.py", ["f0"])], 1)
        conversation = Conversation([{}, {}], initial=[message_event(invalid)])
        with self.assertRaisesRegex(RuntimeError, "latest response"):
            self.manager(conversation).delegate_tasks()
        self.assertEqual(conversation.calls, 2)
        self.assertFalse((self.output / "delegations.json").exists())
        audit = json.loads((self.output / "delegation_validation.json").read_text())
        self.assertEqual(audit["attempts"][0]["plan"], invalid)
        for attempt in audit["attempts"][1:]:
            self.assertIsNone(attempt["plan"])
            self.assertIn("latest response", attempt["error"])

    def test_run_failures_are_preserved_in_validation_audit(self):
        conversation = Conversation([RuntimeError("planner interrupted") for _ in range(3)])
        with self.assertRaisesRegex(RuntimeError, "after 3 attempts"):
            self.manager(conversation).delegate_tasks()
        audit = json.loads((self.output / "delegation_validation.json").read_text())
        self.assertEqual(audit["status"], "failed")
        self.assertEqual(len(audit["attempts"]), 3)
        for attempt in audit["attempts"]:
            self.assertIn("planner interrupted", attempt["run_error"])
            self.assertIsNone(attempt["plan"])
        self.assertFalse((self.output / "delegations.json").exists())

    def test_default_commit0_entrypoint_enforces_given_count_without_manifest(self):
        conversation = Conversation([self.proposal])
        manager = self.manager(conversation, scope=False)
        self.assertEqual(manager.forced_first_round_workers, 8)
        manager.delegate_tasks()
        self.assertIn("exactly 8", conversation.messages[0])

    def test_subset_does_not_accept_added_functions(self):
        expanded = copy.deepcopy(self.proposal)
        expanded["delegation_plan"]["first_round"]["tasks"][0]["functions_to_implement"].append("helper")
        conversation = Conversation([expanded, self.proposal])
        self.manager(conversation, subset=True).delegate_tasks()
        self.assertEqual(conversation.calls, 2)
        self.assertIn("extra=", conversation.messages[1])

    def test_full_scope_accepts_manager_discovered_helper(self):
        expanded = copy.deepcopy(self.proposal)
        expanded["delegation_plan"]["first_round"]["tasks"][0]["functions_to_implement"].append("helper")
        conversation = Conversation([expanded])
        self.manager(conversation).delegate_tasks()
        self.assertEqual(conversation.calls, 1)


if __name__ == "__main__":
    unittest.main()
