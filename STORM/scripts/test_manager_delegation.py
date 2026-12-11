"""Contract tests for manager-owned planning, without SDK or GPU dependencies."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.delegation import validate_manager_delegation


def task(task_id, engineer, path, functions, instruction="Implement the named functions using their documented behavior."):
    return {"task_id": task_id, "engineer_id": engineer, "file_path": path,
            "functions_to_implement": functions, "instruction": instruction}


def plan(tasks, count, remaining=None):
    return {"delegation_plan": {"first_round": {"num_agents": count,
            "reasoning": "Keep related functions together and sequence dependencies.",
            "tasks": tasks}, "remaining_tasks": remaining or []}}


class ManagerDelegationTests(unittest.TestCase):
    def setUp(self):
        self.scope = {"src/parser.py": ["read", "Parser.parse", "decode"],
                      "src/writer.py": ["write"]}
        self.valid = plan([
            task("parse-stage", "engineer_2", "src/parser.py", ["Parser.parse", "decode"]),
            task("read-stage", "engineer_1", "src/parser.py", ["read"]),
            task("write-stage", "engineer_1", "src/writer.py", ["write"], "Reuse the reader's byte format.")], 2)

    def validate(self, value=None, **kwargs):
        options = {"num_workers": 2, "functions_by_file": self.scope, "max_rounds": 1}
        options.update(kwargs)
        return validate_manager_delegation(self.valid if value is None else value, **options)

    def test_keeps_manager_groups_ownership_ids_instructions_and_order(self):
        original = copy.deepcopy(self.valid)
        result = self.validate()
        self.assertEqual(result, original)
        self.assertIsNot(result, self.valid)
        result["delegation_plan"]["first_round"]["tasks"][0]["functions_to_implement"].append("new")
        self.assertEqual(self.valid, original)

    def test_second_repo_single_worker_decides_multiple_files_and_order(self):
        scope = {"engine/state.py": ["State.start", "State.stop"], "cli.py": ["main"]}
        proposal = plan([task("cli-first", "engineer_1", "cli.py", ["main"]),
                         task("lifecycle", "engineer_1", "engine/state.py", ["State.stop", "State.start"])], 1)
        self.assertEqual(validate_manager_delegation(proposal, 1, scope, 1), proposal)

    def test_manager_can_choose_a_different_valid_partition(self):
        proposal = plan([task("all-parser", "engineer_1", "src/parser.py", self.scope["src/parser.py"]),
                         task("writer", "engineer_2", "src/writer.py", ["write"])], 2)
        self.assertEqual(self.validate(proposal), proposal)

    def test_unconstrained_worker_count_still_requires_all_declared_engineers(self):
        self.assertEqual(self.validate(num_workers=None, functions_by_file=None), self.valid)
        self.valid["delegation_plan"]["first_round"]["num_agents"] = 3
        with self.assertRaisesRegex(ValueError, "missing=.*engineer_3"):
            self.validate(num_workers=None)

    def test_rejects_wrong_worker_count_without_rewriting_input(self):
        original = copy.deepcopy(self.valid)
        with self.assertRaisesRegex(ValueError, "must be exactly 4"):
            self.validate(num_workers=4)
        self.assertEqual(self.valid, original)

    def test_rejects_missing_worker_even_when_task_count_is_larger(self):
        for item in self.valid["delegation_plan"]["first_round"]["tasks"]:
            item["engineer_id"] = "engineer_1"
        with self.assertRaisesRegex(ValueError, "missing=.*engineer_2"):
            self.validate()

    def test_rejects_empty_dummy_worker(self):
        self.valid["delegation_plan"]["first_round"]["tasks"][0]["functions_to_implement"] = []
        with self.assertRaisesRegex(ValueError, "nonempty list of named functions"):
            self.validate()

    def test_rejects_malformed_structure_instead_of_producing_fallback(self):
        for value in (None, [], {}, {"assign_task": {"assignments": []}},
                      {"delegation_plan": None}, {"delegation_plan": {"first_round": []}},
                      plan([], 2)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_manager_delegation(value, 2, self.scope)
        del self.valid["delegation_plan"]["remaining_tasks"]
        with self.assertRaisesRegex(ValueError, "remaining_tasks must be a list"):
            self.validate()

    def test_rejects_boolean_or_nonpositive_budgets(self):
        for count in (True, 0, -1, "2", 2.0):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "positive integer"):
                self.validate(num_workers=count)
        for rounds in (False, 0, -2, 1.0):
            with self.subTest(rounds=rounds), self.assertRaisesRegex(ValueError, "positive integer"):
                self.validate(max_rounds=rounds)
        self.valid["delegation_plan"]["first_round"]["num_agents"] = True
        with self.assertRaisesRegex(ValueError, "num_agents must be a positive integer"):
            self.validate()

    def test_rejects_bad_engineer_ids(self):
        for engineer in ("engineer_0", "engineer_3", "engineer_01", "engineer_1 ", 2, None):
            proposal = copy.deepcopy(self.valid)
            proposal["delegation_plan"]["first_round"]["tasks"][0]["engineer_id"] = engineer
            with self.subTest(engineer=engineer), self.assertRaises(ValueError):
                self.validate(proposal)

    def test_rejects_duplicate_task_ids(self):
        tasks = self.valid["delegation_plan"]["first_round"]["tasks"]
        tasks[1]["task_id"] = tasks[0]["task_id"]
        with self.assertRaisesRegex(ValueError, "duplicate task_id"):
            self.validate()

    def test_rejects_shared_function_ownership(self):
        self.valid["delegation_plan"]["first_round"]["tasks"][1]["functions_to_implement"].append("decode")
        with self.assertRaisesRegex(ValueError, "duplicate function assignment src/parser.py:decode"):
            self.validate()

    def test_rejects_duplicate_function_within_one_task(self):
        self.valid["delegation_plan"]["first_round"]["tasks"][0]["functions_to_implement"].append("decode")
        with self.assertRaisesRegex(ValueError, "repeats function"):
            self.validate()

    def test_rejects_missing_and_extra_scope(self):
        self.valid["delegation_plan"]["first_round"]["tasks"][0]["functions_to_implement"] = ["unknown"]
        with self.assertRaisesRegex(ValueError, "missing=.*Parser.parse.*extra=.*unknown"):
            self.validate()

    def test_rejects_ambiguous_paths_instead_of_normalizing(self):
        for path in ("/src/parser.py", "../parser.py", "src/../parser.py", "./src/parser.py",
                     "src//parser.py", "src/parser.py/", "src\\parser.py", "C:/parser.py", " src/parser.py", "src /parser.py"):
            proposal = copy.deepcopy(self.valid)
            proposal["delegation_plan"]["first_round"]["tasks"][0]["file_path"] = path
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.validate(proposal)

    def test_rejects_function_wildcards_signatures_and_whitespace(self):
        for name in ("*", "decode()", "decode ", "Parser. parse", "all functions", "", None):
            proposal = copy.deepcopy(self.valid)
            proposal["delegation_plan"]["first_round"]["tasks"][0]["functions_to_implement"] = [name]
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.validate(proposal)

    def test_rejects_blank_or_placeholder_instruction(self):
        for instruction in ("", " \n", "...", "TODO", {}, None):
            proposal = copy.deepcopy(self.valid)
            proposal["delegation_plan"]["first_round"]["tasks"][0]["instruction"] = instruction
            with self.subTest(instruction=instruction), self.assertRaises(ValueError):
                self.validate(proposal)

    def future_plan(self):
        proposal = copy.deepcopy(self.valid)
        pending = proposal["delegation_plan"]["first_round"]["tasks"].pop()
        del pending["engineer_id"]
        del pending["instruction"]
        pending["depends_on"] = ["src/parser.py"]
        pending["reason_for_delay"] = "Wait for the byte format implementation."
        proposal["delegation_plan"]["remaining_tasks"] = [pending]
        return proposal

    def test_preserves_manager_future_order_and_dependency_reason(self):
        proposal = self.future_plan()
        self.assertEqual(self.validate(proposal, max_rounds=2), proposal)

    def test_rejects_future_work_with_only_one_round(self):
        with self.assertRaisesRegex(ValueError, "max_rounds=1"):
            self.validate(self.future_plan())

    def test_rejects_duplicate_function_across_rounds(self):
        proposal = self.future_plan()
        proposal["delegation_plan"]["remaining_tasks"][0].update(
            file_path="src/parser.py", functions_to_implement=["decode"])
        with self.assertRaisesRegex(ValueError, "duplicate function assignment"):
            self.validate(proposal, max_rounds=2)

    def test_rejects_future_schema_incompatible_with_scheduler(self):
        for changes in ({"depends_on": "src/parser.py"}, {"depends_on": ["../src.py"]},
                        {"depends_on": ["src/parser.py", "src/parser.py"]},
                        {"engineer_id": "engineer_1"}):
            proposal = self.future_plan()
            proposal["delegation_plan"]["remaining_tasks"][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.validate(proposal, max_rounds=2)

    def test_allows_manager_discovered_helpers_only_when_explicitly_enabled(self):
        self.valid["delegation_plan"]["first_round"]["tasks"].append(
            task("helper", "engineer_1", "src/shared.py", ["convert"]))
        with self.assertRaisesRegex(ValueError, "extra=.*src/shared.py:convert"):
            self.validate()
        self.assertEqual(self.validate(allow_additional_functions=True), self.valid)

    def test_additional_function_permission_never_allows_missing_required_work(self):
        self.valid["delegation_plan"]["first_round"]["tasks"][0]["functions_to_implement"] = ["helper"]
        with self.assertRaisesRegex(ValueError, "missing=.*Parser.parse"):
            self.validate(allow_additional_functions=True)


if __name__ == "__main__":
    unittest.main()
