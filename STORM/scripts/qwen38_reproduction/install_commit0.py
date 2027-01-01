"""Bind Commit0 inputs to the pinned PaperBench launcher and fixed dispatcher."""
import importlib.util
import re
from pathlib import Path
import sys

stage, root, reference = map(Path, sys.argv[1:])
source = stage / "source"
sys.path.insert(0, str(reference))
spec = importlib.util.spec_from_file_location("fixed_harness", reference / "install_harness.py")
fixed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixed)
# prepare_plans.py validates the native Commit0 plan schema with the same validator.
fixed.validate_plans = lambda *_: None
fixed.install(stage, root / "plans")
replace = fixed.replace_once

launcher = stage / "base/launch_piecewise.py"
replace(launcher, '            with (out / "seed-proxy.log").open',
        '''            env["STORM_TASK_ID"] = f"commit0:{paper}"
            with (out / "seed-proxy.log").open''')
replace(launcher, '''                        sys.executable, "-u", "run_infer.py", "--task=paperbench",
                        f"--paper_id={paper}", f"--paperbench_dir={bundle / 'data'}",''',
        '''                        sys.executable, "-u", "run_infer.py", "--task=commit0",
                        f"--repo={paper}", f"--dataset_path={bundle / 'data' / 'commit0-suite.json'}",''')
launcher_source, removed = re.subn(
    r'"--(?:code_dev|test_max_depth|judge_model)=[^"]+",[ \t]*',
    "", launcher.read_text(),
)
if removed != 3:
    raise ValueError(f"Expected three PaperBench evaluation flags, removed {removed}")
compile(launcher_source, str(launcher), "exec")
launcher.write_text(launcher_source)

manager = source / "core/manager.py"
replace(manager, '            paper_id = getattr(task.config, "paper_id", None)',
        '            paper_id = getattr(task.config, "paper_id", None) or getattr(task.config, "repo_name", None)')
replace(source / "run_infer.py", "            enable_bg_exploration = is_commit0",
        "            enable_bg_exploration = is_commit0 and not manager.fixed_paperbench_plan")

task = source / "tasks/commit0.py"
text = task.read_text()
begin = text.index("        from datasets import load_from_disk")
end = text.index("        return self.task_data", begin)
replace(task, text[begin:end], '''        from pathlib import Path

        suite = json.loads(Path(self.config.dataset_path).read_text())
        (self.task_data,) = [
            row for row in suite["tasks"]
            if row["repo"].rsplit("/", 1)[-1] == self.config.repo_name
        ]
''')
replace(task, '        branch_cmd = f"cd {work_dir} && git checkout -b openhands"',
        '''        expected = self.task_data["base_commit"]
        quoted_repo = shlex.quote(repo)
        branch_cmd = (
            f"cd {work_dir} && git fetch --depth=1 https://github.com/{quoted_repo}.git {expected} "
            f"&& git checkout -b openhands {expected} "
            f"&& test $(git rev-parse HEAD) = {expected}"
        )''')
replace(task, '        workspace.execute_command(full_cmd, timeout=6000)',
        '        test_result = workspace.execute_command(full_cmd, timeout=6000)')
replace(task, '            "exit_code": str(output_result.exit_code),',
        '            "exit_code": str(test_result.exit_code),')

replace(task, 'import tarfile\n', 'import tarfile\nimport time\n')
replace(task, '            result = workspace.execute_command(clone_cmd, timeout=600)',
        '''            for attempt in range(3):
                result = workspace.execute_command(clone_cmd, timeout=600)
                failure = (result.stderr or "") + (result.stdout or "")
                transient = any(marker in failure for marker in (
                    "Could not resolve host", "Connection reset", "Connection timed out",
                    "HTTP 502", "HTTP 503",
                ))
                if result.exit_code == 0 or not transient or attempt == 2:
                    break
                time.sleep(2 ** attempt)''')
replace(task, '''            f"cd {work_dir} && git fetch --depth=1 https://github.com/{quoted_repo}.git {expected} "
            f"&& git checkout -b openhands {expected} "''',
        '''            f"cd {work_dir} && "
            f"(test $(git rev-parse HEAD) = {expected} || "
            f"git fetch --depth=1 https://github.com/{quoted_repo}.git {expected}) "
            f"&& git checkout -b openhands {expected} "''')

replace(task, '''        self._checked_setup_command(
            workspace, prefix + "python -m pip install -e .",
            "Editable task installation",
        )''',
        '''        if self.config.repo_name in {"tinydb", "voluptuous", "marshmallow", "imapclient", "babel"}:
            # Import the active checkout or worker worktree without building starter
            # package metadata, which can import intentionally incomplete code.
            package_dir = self.task_data["src_dir"].rstrip("/")
            hook = (
                "import pathlib, sys; cwd = pathlib.Path.cwd(); "
                f"root = next((p for p in (cwd, *cwd.parents) if "
                f"(p / {package_dir!r}).is_dir() and (p / '.git').exists()), None); "
                "sys.path[:0] = [str(root / 'src'), str(root)] if root else []"
            )
            install_hook = (
                "from pathlib import Path; import sysconfig; "
                "target = Path(sysconfig.get_path('purelib')) / 'storm_commit0_source.pth'; "
                f"target.write_text({hook!r} + chr(10))"
            )
            self._checked_setup_command(
                workspace, prefix + "python -c " + shlex.quote(install_hook),
                "Commit0 source path setup",
            )
        else:
            self._checked_setup_command(
                workspace, prefix + "python -m pip install -e .",
                "Editable task installation",
            )''')
replace(task, '''        # Read results
        output_result = workspace.execute_command(
            f"cat {work_dir}/test_output.txt", timeout=60
        )
        test_output = output_result.stdout if output_result.exit_code == 0 else ""

        report_result = workspace.execute_command(
            f"cat {work_dir}/report.json", timeout=60
        )
        report_json = report_result.stdout if report_result.exit_code == 0 else "{}"''',
        '''        # The terminal caps stdout, so transfer the actual files from the task.
        from pathlib import Path

        with tempfile.TemporaryDirectory(prefix="commit0-pytest-") as tmp:
            local_output = Path(tmp) / "test_output.txt"
            local_report = Path(tmp) / "report.json"
            workspace.file_download(f"{work_dir}/test_output.txt", local_output)
            test_output = local_output.read_text(errors="replace")
            evidence_dir = os.environ.get("STORM_COMMIT0_TEST_OUTPUT_DIR")
            if evidence_dir:
                evidence = Path(evidence_dir)
                (evidence / f"{self.config.repo_name}_test_output.txt").write_text(test_output)
                (evidence / f"{self.config.repo_name}_pytest_exit_code.txt").write_text(
                    str(test_result.exit_code) + "\\n"
                )
            report_exists = workspace.execute_command(
                f"test -s {shlex.quote(work_dir + '/report.json')}", timeout=30
            )
            if report_exists.exit_code == 0:
                workspace.file_download(f"{work_dir}/report.json", local_report)
                report_json = local_report.read_text()
            else:
                # Pytest exits before the JSON plugin runs if conftest imports
                # broken submitted code. Preserve the actual zero-test outcome.
                if (test_result.exit_code != 4
                        or "ImportError while loading conftest" not in test_output
                        or "E   " not in test_output):
                    raise RuntimeError(
                        f"Missing pytest report (exit {test_result.exit_code}); "
                        "see archived test output"
                    )
                report_json = json.dumps({
                    "exitcode": 4,
                    "summary": {"passed": 0, "total": 0, "collected": 0, "error": 1},
                    "collection_failure": "conftest import error; see test output",
                })
        if not isinstance(json.loads(report_json).get("summary"), dict):
            raise ValueError("Missing summary in Commit0 pytest report")''')

# Bound hangs in generated code without discarding the completed tests.
replace(task, "pip install commit0 pytest-json-report pytest-cov",
        "pip install commit0 pytest-json-report pytest-cov pytest-timeout==2.4.0")
replace(task, 'f"--continue-on-collection-errors "',
        'f"--continue-on-collection-errors --timeout=120 --timeout-method=signal "')

# A final-pytest timeout can be retried on the already generated candidate.
# This branch still uses the same Commit0 task image, checkout, and test target.
replace(source / "run_infer.py", "            manager.setup_workspace()\n",
        '''            manager.setup_workspace()
            os.environ["STORM_COMMIT0_TEST_OUTPUT_DIR"] = str(workflow_config.output_dir)
            retest_patch = os.environ.get("COMMIT0_RETEST_PATCH")
            if retest_patch:
                import hashlib
                import shlex
                import tempfile

                patch_path = Path(retest_patch)
                raw = patch_path.read_bytes()
                expected = task_module.task_data["base_commit"]
                if (f"# Base commit: {expected}\\n".encode() not in raw[:256]
                        or b"diff --git " not in raw):
                    raise ValueError("Retest patch does not match the pinned Commit0 starter")
                with tempfile.TemporaryDirectory(prefix="commit0-retest-patch-") as local:
                    staged_patch = Path(local) / "patch.diff"
                    staged_patch.write_bytes(raw.rstrip(b"\\n") + b"\\n")
                    remote_patch = "/tmp/storm-commit0-retest.patch"
                    workspace.file_upload(staged_patch, remote_patch)
                command = (
                    f"cd {shlex.quote(manager.repo_dir)} && "
                    f"git apply --check --index {remote_patch} && git apply --index {remote_patch}"
                )
                result = workspace.execute_command(command, timeout=120)
                if result.exit_code != 0:
                    raise RuntimeError("Cannot apply archived patch: " + result.stderr)
                pytest_results = task_module.evaluate(workspace)
                output = Path(workflow_config.output_dir)
                report = json.loads(pytest_results["report_json"])
                report["source"] = "pytest_saved_patch_retest"
                report["retest"] = {
                    "source_attempt": patch_path.parent.name,
                    "patch_sha256": hashlib.sha256(raw).hexdigest(),
                    "test_isolation": "one pytest-xdist worker with per-test thread timeout",
                }
                (output / "report.json").write_text(json.dumps(report) + "\\n")
                stem = task_module.config.repo_name
                (output / f"{stem}_test_output.txt").write_text(pytest_results["test_output"])
                (output / f"{stem}_pytest_exit_code.txt").write_text(pytest_results["exit_code"] + "\\n")
                return
''')
replace(task, '        full_cmd = (\n',
        '''        retest_options = ""
        if os.environ.get("COMMIT0_RETEST_PATCH"):
            self._checked_setup_command(
                workspace, "python -m pip install pytest-xdist==3.8.0",
                "Install pytest process isolation for timed-out candidate",
            )
            retest_options = "-n 1 --max-worker-restart 140 "
        timeout_method = "thread" if retest_options else "signal"
        full_cmd = (
''')
replace(task, 'f"--continue-on-collection-errors --timeout=120 --timeout-method=signal "',
        'f"--continue-on-collection-errors --timeout=120 --timeout-method={timeout_method} {retest_options}"')
