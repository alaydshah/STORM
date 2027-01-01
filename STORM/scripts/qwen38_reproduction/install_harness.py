"""Install fixed two-round dispatch on an isolated PaperBench staging checkout."""
import importlib.util
import json
from pathlib import Path
import shlex
import sys


GRADE_ARCHIVE = """\
import os
from pathlib import PurePosixPath
import subprocess
import tarfile

omitted = 0
git_dir = "submission/.git"
clean_index = {"HEAD", "index", "objects", "refs"}
indexed = set()
parents = set()
if os.environ.get("STORM_ARCHIVE_INDEX_ONLY") == "1":
    names = subprocess.check_output(["git", "-C", "submission", "ls-files", "-z"])
    indexed = {os.fsdecode(name) for name in names.split(b"\\0") if name}
    indexed.add(".git")
    parents = {str(parent) for name in indexed for parent in PurePosixPath(name).parents}

def include(member):
    global omitted
    if member.name.startswith(git_dir + "/"):
        relative = member.name.removeprefix(git_dir + "/")
        # The grader needs the index for git clean, but never reads Git objects.
        if relative not in clean_index and not relative.startswith("sharedindex."):
            return None
    elif indexed and member.name not in {"submission", git_dir}:
        relative = member.name.removeprefix("submission/")
        if relative not in (parents if member.isdir() else indexed):
            return None
    elif member.isfile() and member.size > 10 * 1024 * 1024:
        omitted += 1
        return None
    return member

with tarfile.open("submission.tar.gz", "w:gz", compresslevel=1) as archive:
    archive.add("submission", arcname="submission", filter=include)
print(f"[Tarball] Skipped {omitted} files above the Code-Dev size limit")
"""


def replace_once(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise ValueError(f"{path}: expected one occurrence of {old!r}")
    updated = text.replace(old, new)
    if path.suffix == ".py":
        compile(updated, str(path), "exec")
    path.write_text(updated)


def validate_plans(source, plans):
    spec = importlib.util.spec_from_file_location("delegation", source / "core/delegation.py")
    delegation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(delegation)
    for paper in sorted(path.stem for path in plans.glob("*.json")):
        plan, digest = delegation.load_paperbench_fixed_plan(plans / f"{paper}.json", paper, 8, 2)
        first = plan["delegation_plan"]["first_round"]["tasks"]
        second = plan["fixed_second_round"]
        delegation.validate_manager_delegation(
            {"assignment_rounds": 2, "delegation_plan": {
                "first_round": {"num_agents": 8, "tasks": second}, "remaining_tasks": []}},
            num_workers=8, max_rounds=2,
        )
        ownership = lambda tasks: sorted((t["engineer_id"], t["file_path"]) for t in tasks)
        if len(first) != 8 or len(second) != 8 or ownership(first) != ownership(second):
            raise ValueError(f"{paper}: each worker must retain a unique module in both rounds")
        if {t["task_id"] for t in first} & {t["task_id"] for t in second}:
            raise ValueError(f"{paper}: task IDs must be unique across both rounds")
        print(json.dumps(dict(paper=paper, fixed_plan_sha256=digest)))


def install(stage, plans):
    source = stage / "source"
    validate_plans(source, plans)
    runtime = source / "core/experiment_runtime.py"
    replace_once(
        runtime,
        '    pause_error = None\n    try:\n        bounded_call("pause_request", conversation.pause, deadline)',
        '''    terminal = {"paused", "finished", "error", "stuck"}

    def confirm_stopped():
        def reconcile_events():
            reconcile = getattr(getattr(conversation.state, "events", None), "reconcile", None)
            if callable(reconcile):
                reconcile()

        bounded_call("event_reconcile", reconcile_events, time.monotonic() + timeout)
        return status

    pause_error = None
    if callable(getattr(conversation.state, "refresh_from_server", None)):
        try:
            raw_status, in_progress = bounded_call(
                "initial_status", read_status, time.monotonic() + min(5, timeout / 4))
        except RemoteWorkerStopError:
            pass
        else:
            status = str(getattr(raw_status, "value", raw_status)).lower()
            if status in terminal and in_progress is False:
                return confirm_stopped()
    try:
        bounded_call("pause_request", conversation.pause, deadline)''',
    )
    replace_once(
        runtime,
        '    terminal = {"paused", "finished", "error", "stuck"}\n    while time.monotonic() < deadline:',
        "    while time.monotonic() < deadline:",
    )
    replace_once(
        runtime,
        '''            def reconcile_events():
                reconcile = getattr(getattr(conversation.state, "events", None), "reconcile", None)
                if callable(reconcile):
                    reconcile()

            bounded_call("event_reconcile", reconcile_events, time.monotonic() + timeout)
            return status''',
        "            return confirm_stopped()",
    )
    manager = source / "core/manager.py"
    anchor = '''        engineer_id = completed_result.engineer_id
        if completed_result.merged and completed_result.success:'''
    replace_once(manager, anchor, '''        if self.fixed_paperbench_plan and "fixed_second_round" in self.fixed_paperbench_plan:
            completed_first = {r.engineer_id for r in all_completed if r.round_num == 1}
            specs = self.fixed_paperbench_plan["fixed_second_round"]
            roster = {task["engineer_id"] for task in specs}
            if completed_first != roster:
                return {"assignments": [], "status": "waiting_for_round_one"}
            available = set(idle_agents or []) | {completed_result.engineer_id}
            available -= set(running_agents or []) | set(finished_agents or [])
            dispatched = getattr(self, "_fixed_second_dispatched", set())
            assignments = []
            for spec in specs:
                owner = spec["engineer_id"]
                if owner not in available or owner in dispatched:
                    continue
                assignments.append(SubAgent(**spec, submission_path=self.task.get_work_dir()))
                dispatched.add(owner)
                self.log(f"Fixed round-2 dispatch: {owner} -> {spec['task_id']}")
            self._fixed_second_dispatched = dispatched
            if assignments:
                self.current_round = 2
            return {"assignments": assignments, "status": "assigned" if assignments else "no_tasks"}

        engineer_id = completed_result.engineer_id
        if completed_result.merged and completed_result.success:''')
    subagent = source / "core/subagent.py"
    old = "                    if not result.merged and runner.can_accept_more_tasks():"
    replace_once(subagent, old, '''                    fixed_plan = getattr(manager, "fixed_paperbench_plan", None)
                    fixed_followup = isinstance(fixed_plan, dict) and "fixed_second_round" in fixed_plan
                    if not fixed_followup and not result.merged and runner.can_accept_more_tasks():''')
    launcher = stage / "base/launch_piecewise.py"
    replace_once(launcher, '''            env.pop("STORM_PAPERBENCH_FIXED_PLAN_FILE", None)''',
                 '''            env.pop("STORM_PAPERBENCH_MODEL_PLAN", None)
            env["STORM_PAPERBENCH_FIXED_PLAN_FILE"] = str(bundle / "plans" / f"{paper}.json")''')
    task = source / "tasks/paperbench.py"
    replace_once(
        task,
        "        # Install pre-commit hook to enforce 1GB total tracked file size limit",
        '''        if os.environ.get("STORM_FRE_REPAIR_RERUN") == "1":
            from core.fre_collect import GENERATED_SUFFIXES
            exclusions = "\\n".join("*" + suffix for suffix in GENERATED_SUFFIXES)
            workspace.execute_command(
                "cd /workspace/submission && cat >> .git/info/exclude <<'FRE_GENERATED'\\n"
                + exclusions + "\\nFRE_GENERATED",
                timeout=30,
            )

        # Install pre-commit hook to enforce 1GB total tracked file size limit''',
    )
    replace_once(
        manager,
        '''        add_cmd = f"cd {self.repo_dir} && git add -A"
        self.workspace.execute_command(add_cmd, timeout=60)''',
        '''        fre_repair = os.environ.get("STORM_FRE_REPAIR_RERUN") == "1"
        if not fre_repair:
            add_cmd = f"cd {self.repo_dir} && git add -A"
            self.workspace.execute_command(add_cmd, timeout=60)''',
    )
    replace_once(
        manager,
        "        commit_result = self.workspace.execute_command(commit_cmd, timeout=60)",
        '''        if fre_repair:
            from core.fre_collect import remote_command
            commit_cmd = remote_command(self.repo_dir, engineer_id, commit_msg)
        commit_result = self.workspace.execute_command(commit_cmd, timeout=120 if fre_repair else 60)
        if fre_repair:
            for line in (commit_result.stdout or "").splitlines():
                if line.startswith("FRE_COLLECT "):
                    self.log(line)''',
    )
    replace_once(
        source / "run_infer.py",
        '                    status = "SUCCESS" if r.success else "FAILED"',
        '''                    if os.environ.get("STORM_FRE_REPAIR_RERUN") == "1":
                        status = "SUCCESS" if r.merged else "FAILED"
                        print(f"FRE_COLLECT owner={r.engineer_id} round={r.round_num} "
                              f"worker_success={r.success} edited={r.successful_file_edit_count} "
                              f"collected={r.merged} method={r.merge_method}")
                    else:
                        status = "SUCCESS" if r.success else "FAILED"''',
    )
    replace_once(
        task,
        '            print("[PaperBench] code_dev mode: skipping reproduce.sh execution")',
        '            print("[PaperBench] Code-Dev scoring deferred until submission is archived")\n'
        '            return result',
    )
    archive_command = "cd /workspace && python3 -c " + shlex.quote(GRADE_ARCHIVE)
    replace_once(
        source / "run_infer.py",
        'tar_cmd = "cd /workspace && tar -czf submission.tar.gz submission"\n'
        "                    tar_result = workspace.execute_command(tar_cmd, timeout=300)\n"
        "                    if tar_result.exit_code == 0:\n"
        "                        final_sub_dir =",
        f"tar_cmd = {archive_command!r}\n"
        '                    if os.environ.get("STORM_ARCHIVE_INDEX_ONLY") == "1":\n'
        '                        tar_cmd = tar_cmd.replace("&& python3 ", "&& STORM_ARCHIVE_INDEX_ONLY=1 python3 ", 1)\n'
        "                    tar_result = workspace.execute_command(tar_cmd, timeout=900)\n"
        "                    if tar_result.exit_code == 0:\n"
        "                        print(tar_result.stdout)\n"
        "                        final_sub_dir =",
    )


if __name__ == "__main__":
    install(Path(sys.argv[1]), Path(sys.argv[2]))
