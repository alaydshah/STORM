"""Deterministic allocation contract and integer-boundary regression tests."""
from collections import Counter
from itertools import product
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.delegation import build_file_proportional_delegation, validate_manager_delegation


class FileProportionalTests(unittest.TestCase):
    def test_cachetools_scales(self):
        scope = {"func.py": [f"f{i}" for i in range(6)], "keys.py": [f"k{i}" for i in range(4)]}
        for workers, expected in [(1, {"func.py": 1, "keys.py": 1}),
                                  (2, {"func.py": 1, "keys.py": 1}),
                                  (4, {"func.py": 2, "keys.py": 2}),
                                  (8, {"func.py": 5, "keys.py": 3}),
                                  (10, {"func.py": 6, "keys.py": 4})]:
            with self.subTest(workers=workers):
                plan = build_file_proportional_delegation(scope, workers)
                tasks = plan["delegation_plan"]["first_round"]["tasks"]
                self.assertEqual(dict(Counter(t["file_path"] for t in tasks)), expected)
                self.assertEqual(len({t["engineer_id"] for t in tasks}), workers)
                self.assertEqual(plan["delegation_plan"]["remaining_tasks"], [])

    def test_fewer_workers_keep_files_whole_and_balance_load(self):
        scope = {"a.py": ["a", "b", "c", "d"], "b.py": ["e", "f", "g"],
                 "c.py": ["h", "i"], "d.py": ["j"]}
        tasks = build_file_proportional_delegation(scope, 2)["delegation_plan"]["first_round"]["tasks"]
        loads = Counter()
        for task in tasks:
            self.assertEqual(task["functions_to_implement"], scope[task["file_path"]])
            loads[task["engineer_id"]] += len(task["functions_to_implement"])
        self.assertEqual(sorted(loads.values()), [5, 5])

    def test_quota_bounds_coverage_and_determinism_across_small_inventories(self):
        for sizes in product(range(1, 5), repeat=3):
            scope = {f"file{i}.py": [f"f{j}" for j in range(size)] for i, size in enumerate(sizes)}
            for workers in range(1, sum(sizes) + 1):
                with self.subTest(sizes=sizes, workers=workers):
                    plan = build_file_proportional_delegation(scope, workers)
                    self.assertEqual(validate_manager_delegation(plan, workers, scope, 1), plan)
                    self.assertEqual(build_file_proportional_delegation(dict(reversed(list(scope.items()))), workers), plan)
                    tasks = plan["delegation_plan"]["first_round"]["tasks"]
                    for path, names in scope.items():
                        chunks = [t["functions_to_implement"] for t in tasks if t["file_path"] == path]
                        self.assertEqual([name for chunk in chunks for name in chunk], names)
                        self.assertLessEqual(max(map(len, chunks)) - min(map(len, chunks)), 1)

    def test_minimum_worker_per_file_under_extreme_imbalance(self):
        scope = {"a.py": [f"f{i}" for i in range(100)], "b.py": ["b"], "c.py": ["c"]}
        tasks = build_file_proportional_delegation(scope, 4)["delegation_plan"]["first_round"]["tasks"]
        self.assertEqual(Counter(t["file_path"] for t in tasks), {"a.py": 2, "b.py": 1, "c.py": 1})

    def test_rejects_infeasible_or_malformed_scope(self):
        for scope, workers in [({}, 1), ({"a.py": []}, 1), ({"a.py": ["a"]}, 2),
                               ({"a.py": ["a", "a"]}, 1), ({"../a.py": ["a"]}, 1),
                               ({"a.py": ["a"]}, True), ({"a.py": ["a"]}, 0)]:
            with self.subTest(scope=scope, workers=workers), self.assertRaises(ValueError):
                build_file_proportional_delegation(scope, workers)


if __name__ == "__main__":
    unittest.main()
