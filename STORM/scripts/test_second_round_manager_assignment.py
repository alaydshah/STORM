import ast
import asyncio
import contextlib
import io
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]


def load_pool():
    tree = ast.parse((ROOT / "core/subagent.py").read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
              and n.name == "run_subagents_parallel")
    namespace = {"asyncio": asyncio, "datetime": datetime}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "subagent.py", "exec"), namespace)
    return namespace["run_subagents_parallel"]


def task(task_id, engineer_id="engineer_1"):
    return NS(engineer_id=engineer_id, task_id=task_id, current_round=1,
              file_path="lib/a.py", functions_to_implement=["a"],
              instruction="implement " + task_id)


class Runner:
    def __init__(self, engineer_id="engineer_1", delay=0):
        self.subagent = task("initial", engineer_id)
        self.delay = delay
        self.max_rounds_chat = 2
        self.completed_rounds = 0
        self.stop_unconfirmed = False
        self.calls = []
        self.result = None
        self.last_result = None
        self.prompts = {"auto_reassign": "repeat"}

    async def run_async(self):
        if self.delay:
            await asyncio.sleep(self.delay)
        self.calls.append(self.subagent.task_id)
        self.completed_rounds += 1
        self.last_result = NS(
            engineer_id=self.subagent.engineer_id, task_id=self.subagent.task_id,
            round_num=self.subagent.current_round, file_path="lib/a.py",
            successful_file_edit_count=0, successful_file_edit_paths=[],
            success=False, error="", end_time=datetime.now().isoformat(), merged=False)
        return self.last_result

    def can_accept_more_tasks(self):
        return self.completed_rounds < self.max_rounds_chat

    def update_task(self, new):
        self.subagent = new

    def create_result(self):
        return self.last_result

    def cleanup(self):
        pass


def task_module():
    module = Mock()
    for name in ("get_completion_print_lines", "get_new_task_print_lines",
                 "get_execution_summary_lines"):
        getattr(module, name).return_value = []
    module.get_auto_reassign_instruction_args.return_value = {}
    return module


def run_pool(runners, manager):
    with contextlib.redirect_stdout(io.StringIO()):
        return asyncio.run(load_pool()(
            runners, manager=manager, task_module=task_module(),
            enable_background_exploration=False, max_subagents=len(runners)))


class SecondRoundTests(unittest.TestCase):
    def test_fixed_first_round_does_not_block_original_no_change_retry(self):
        first = Runner()
        slow = Runner("engineer_2", delay=0.02)
        original_run = first.run_async

        async def checked_run():
            if first.completed_rounds:
                self.assertEqual(slow.completed_rounds, 0)
            return await original_run()

        first.run_async = checked_run
        manager = Mock()
        manager.delegation_mode = "file_proportional"
        manager.collect_and_commit.return_value = {"merged": False}
        results = run_pool([first, slow], manager)
        self.assertEqual(first.calls, ["initial", "initial"])
        self.assertEqual(len(results), 4)
        manager.assign_task.assert_not_called()

    def test_manager_assigns_followup_before_other_first_round_worker_finishes(self):
        first = Runner()
        slow = Runner("engineer_2", delay=0.02)
        manager = Mock()
        manager.collect_and_commit.return_value = {"merged": True}

        def assign(**kwargs):
            if kwargs["completed_result"].engineer_id == "engineer_1" and first.completed_rounds == 1:
                self.assertEqual(slow.completed_rounds, 0)
                self.assertEqual(kwargs["running_agents"], ["engineer_2"])
                self.assertEqual([r.engineer_id for r in kwargs["all_completed"]], ["engineer_1"])
                return {"assignments": [task("followup")]}
            return {"assignments": []}

        manager.assign_task.side_effect = assign
        results = run_pool([first, slow], manager)
        self.assertEqual(first.calls, ["initial", "followup"])
        self.assertEqual(len(results), 3)

    def test_manager_prompt_summarizes_only_completed_worker(self):
        tree = ast.parse((ROOT / "core/manager.py").read_text())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Manager")
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "assign_task")
        namespace = {
            "datetime": datetime,
            "count_llm_iterations": lambda events: 0,
            "extract_conversation_metrics": lambda conversation: {"cost": 0, "total_tokens": 0},
            "extract_json_from_events": lambda events, key_to_find: {"assign_task": {"reasoning": "continue"}},
            "SubAgent": lambda **fields: NS(**fields),
        }
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "manager.py", "exec"), namespace)
        first = NS(engineer_id="engineer_1", task_id="initial", round_num=1, merged=True,
                   success=True, file_path="lib/a.py", successful_file_edit_count=1, error="")
        other = NS(engineer_id="engineer_2", task_id="other", round_num=1, merged=False,
                   success=False, file_path="lib/b.py", successful_file_edit_count=0, error="")
        module = Mock()
        module.build_completed_task_summary.side_effect = lambda r, status: f"{r.engineer_id}: {status}"
        module.extract_assignments.return_value = [{"engineer_id": "engineer_1", "task_id": "next"}]
        module.get_assign_context.return_value = {}
        module.get_assigned_targets.return_value = ["engineer_1"]
        module.get_assign_event_extras.return_value = {}
        conversation = NS(state=NS(events=[]), send_message=Mock(), run=Mock())
        manager = NS(task=module, conversation=conversation,
                     config=NS(max_rounds_chat=2, manager_max_iterations=50),
                     prompts={"assign_task": "{completed_task_summary}"}, workspace=Mock(),
                     repo_dir=".", delegation_plan=None, output_logger=Mock(), current_round=1,
                     assign_task_total_time=0, assign_task_total_cost=0,
                     assign_task_total_tokens=0, log=Mock(), save_events=Mock())
        result = namespace["assign_task"](manager, first, [first, other], [], idle_agents=["engineer_1"])
        self.assertEqual([a.task_id for a in result["assignments"]], ["next"])
        prompt = conversation.send_message.call_args.args[0]
        self.assertIn("engineer_1: success", prompt)
        self.assertNotIn("engineer_2: failed", prompt)


if __name__ == "__main__":
    unittest.main()
