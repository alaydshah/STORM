"""Exercise the final Commit0 evaluator with a test that cannot be interrupted by an exception."""

import json
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tasks.commit0 import Commit0Config, Commit0Task


class EvaluationTimeoutTests(unittest.TestCase):
    def test_timeout_is_reported_and_remaining_cases_run(self):
        with TemporaryDirectory() as tmp:
            work_dir = Path(tmp)
            (work_dir / "test_timeout.py").write_text(
                "import time\n\n"
                "def test_hangs():\n"
                "    while True:\n"
                "        try:\n"
                "            time.sleep(0.01)\n"
                "        except BaseException:\n"
                "            pass\n\n"
                "def test_runs_after_timeout():\n"
                "    assert True\n"
            )
            task = Commit0Task(Commit0Config(repo_name="simpy"))
            task.get_work_dir = Mock(return_value=tmp)
            task.task_data = {
                "test_cmd": f"{shlex.quote(sys.executable)} -m pytest -q",
                "test_dir": "test_timeout.py",
            }

            def execute(command, timeout):
                if "git " in command:
                    return SimpleNamespace(exit_code=0, stdout="")
                result = subprocess.run(
                    ["bash", "-c", command], capture_output=True, text=True,
                    timeout=min(timeout, 15),
                )
                return SimpleNamespace(exit_code=result.returncode, stdout=result.stdout)

            workspace = Mock()
            workspace.execute_command.side_effect = execute
            with patch("tasks.commit0.PYTEST_CASE_TIMEOUT", 1):
                evaluated = task.evaluate(workspace)

            self.assertEqual((evaluated["passed"], evaluated["failed"]), (1, 1))
            tests = json.loads(evaluated["report_json"])["tests"]
            self.assertEqual(
                [(case["nodeid"], case["outcome"]) for case in tests],
                [
                    ("test_timeout.py::test_hangs", "failed"),
                    ("test_timeout.py::test_runs_after_timeout", "passed"),
                ],
            )


if __name__ == "__main__":
    unittest.main()
