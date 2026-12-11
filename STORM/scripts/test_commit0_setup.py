"""Environment failures must stop task setup before any agent work."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tasks.commit0 import Commit0Config, Commit0Task


def result(code=0, stdout="ok", stderr=""):
    return SimpleNamespace(exit_code=code, stdout=stdout, stderr=stderr)


class SetupTests(unittest.TestCase):
    def test_each_setup_failure_stops_remaining_commands_and_preserves_diagnostics(self):
        labels = ["Task Python preflight", "Test tooling installation",
                  "Editable task installation", "Test tooling import"]
        for index, label in enumerate(labels):
            with self.subTest(stage=label):
                workspace = Mock()
                workspace.execute_command.side_effect = (
                    [result()] * index + [result(23, "pip detail", "permission denied")]
                )
                task = Commit0Task(Commit0Config(repo_name="cachetools"))
                with self.assertRaises(RuntimeError) as error:
                    task.setup_python_environment(workspace)
                self.assertIn(label, str(error.exception))
                self.assertIn("exit 23", str(error.exception))
                self.assertIn("pip detail", str(error.exception))
                self.assertIn("permission denied", str(error.exception))
                self.assertEqual(workspace.execute_command.call_count, index + 1)

    def test_repo_name_need_not_be_importable_and_editable_install_is_last(self):
        workspace = Mock()
        workspace.execute_command.return_value = result()
        Commit0Task(Commit0Config(repo_name="pyjwt")).setup_python_environment(workspace)
        commands = [call.args[0] for call in workspace.execute_command.call_args_list]
        self.assertIn("sys.prefix != sys.base_prefix", commands[0])
        self.assertIn("TemporaryFile(dir=site)", commands[0])
        self.assertIn("python -m pip install commit0", commands[1])
        self.assertIn("python -m pip install -e .", commands[2])
        self.assertIn("import pytest, pytest_jsonreport, pytest_cov", commands[3])
        self.assertTrue(all("import pyjwt" not in cmd for cmd in commands))
        self.assertTrue(all("| tail" not in cmd for cmd in commands))

    def test_full_workspace_setup_propagates_environment_failure(self):
        task = Commit0Task(Commit0Config(repo_name="cachetools"))
        task.task_data = {"repo": "commit-0/cachetools"}
        task.upload_local_mirror = Mock(return_value=None)
        workspace = Mock()
        workspace.execute_command.side_effect = [result(), result(), result(1, stderr="rebuild image")]
        with self.assertRaisesRegex(RuntimeError, "Task Python preflight"):
            task.setup_workspace(workspace)
        self.assertEqual(workspace.execute_command.call_count, 3)


if __name__ == "__main__":
    unittest.main()
