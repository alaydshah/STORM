"""Check JSON provenance against SDK-shaped events without model/runtime calls."""

import ast
import json
from pathlib import Path
import re
from types import SimpleNamespace as Event
import unittest


def load_extractor():
    source = Path(__file__).resolve().parents[1] / "core/utils.py"
    names = {"sanitize_json_string", "parse_json_from_response",
             "_assistant_response_texts", "extract_json_from_events"}
    nodes = [node for node in ast.parse(source.read_text()).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {"json": json, "re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    return namespace["extract_json_from_events"]


def message(text, source="agent", role="assistant", kind="MessageEvent"):
    return Event(kind=kind, source=source,
                 llm_message=Event(role=role, content=[Event(text=text)]))


class AssistantJsonExtractionTests(unittest.TestCase):
    def setUp(self):
        self.extract = load_extractor()
        self.plan = {"delegation_plan": {"name": "actual response"}}
        self.text = json.dumps(self.plan)

    def test_prompt_template_cannot_substitute_for_missing_response(self):
        events = [message(self.text, source="user", role="user"),
                  message("I need to inspect another file first.")]
        self.assertIsNone(self.extract(events, "delegation_plan"))

    def test_non_assistant_events_are_rejected_even_with_matching_json(self):
        events = [
            message(self.text, source="user", role="assistant"),
            message(self.text, source="agent", role="user"),
            message(self.text, source="agent", role="system"),
            message(self.text, source="agent", role="tool"),
            message(self.text, source=None),
            message(self.text, role=None),
            message(self.text, source="environment", kind="ObservationEvent"),
            message(self.text, kind="SystemPromptEvent"),
            message(self.text, kind="StreamingDeltaEvent"),
            message(self.text, kind="Condensation"),
            message(self.text, kind="AgentErrorEvent"),
        ]
        for event in events:
            with self.subTest(kind=event.kind, source=event.source,
                              role=event.llm_message.role):
                self.assertIsNone(self.extract([event], "delegation_plan"))

    def test_latest_assistant_plan_survives_later_prompt_and_observation(self):
        earlier = message('{"delegation_plan": {"name": "earlier"}}')
        events = [earlier, message("```json\n" + self.text + "\n```"),
                  message('{"delegation_plan": {"name": "template"}}',
                          source="user", role="user"),
                  message(self.text, source="environment", kind="ObservationEvent")]
        self.assertEqual(self.extract(events, "delegation_plan"), self.plan)

    def test_fragments_in_one_assistant_message_are_joined(self):
        event = message("")
        event.llm_message.content = [Event(text=self.text[:19]), Event(text=self.text[19:])]
        self.assertEqual(self.extract([event], "delegation_plan"), self.plan)

    def test_public_action_text_is_supported_without_executed_tool(self):
        event = Event(kind="ActionEvent", source="agent", action=None,
                      tool_name="terminal", thought=[Event(text=self.text)])
        self.assertEqual(self.extract([event], "delegation_plan"), self.plan)

    def test_finish_message_takes_precedence_over_public_action_text(self):
        event = Event(kind="ActionEvent", source="agent", tool_name="finish",
                      action=Event(kind="FinishAction", message=self.text),
                      thought=[Event(text='{"delegation_plan": {"name": "draft"}}')])
        self.assertEqual(self.extract([event], "delegation_plan"), self.plan)

    def test_tool_arguments_and_reasoning_are_not_plans(self):
        event = Event(kind="ActionEvent", source="agent", tool_name="terminal",
                      action=Event(kind="TerminalAction", message=self.text,
                                   command=self.text), thought=[], reasoning_content=self.text)
        msg = message("No plan produced.")
        msg.llm_message.reasoning_content = self.text
        msg.reasoning_content = self.text
        self.assertIsNone(self.extract([event, msg], "delegation_plan"))

    def test_malformed_response_cannot_fall_back_to_prompt_template(self):
        events = [message(self.text, source="user", role="user"),
                  message('{"delegation_plan": {"tasks":')]
        self.assertIsNone(self.extract(events, "delegation_plan"))

    def test_other_manager_json_keys_and_keyless_fallback_remain_supported(self):
        for key in ("scan_sizing", "assign_task", "task_assignment", "next_task"):
            with self.subTest(key=key):
                payload = {key: {"count": 2}}
                self.assertEqual(self.extract([message(json.dumps(payload))], key), payload)
                self.assertEqual(self.extract([message(json.dumps(payload))]), payload)


if __name__ == "__main__":
    unittest.main()
