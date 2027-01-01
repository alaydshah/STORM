"""Score archived PaperBench Code-Dev submissions with one fixed judge."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

MODEL = "claude-sonnet-4-6"


def read_json(path):
    return json.loads(path.read_text())


def completed_candidate(path, paper, expected_plan):
    archive = path / "final_submission" / "submission.tar.gz"
    if not archive.is_file() or not archive.stat().st_size or not (path / "rollout.exit").is_file():
        return None
    if (path / "rollout.exit").read_text().strip() != "0":
        raise ValueError(f"Rollout failed: {path}")
    audit = read_json(path / "delegation_validation.json")
    if expected_plan is None:
        actual = hashlib.sha256((path / "delegations.json").read_bytes()).hexdigest()
        if (audit.get("planner") != "paperbench_model_plan" or audit.get("status") != "validated"
                or audit.get("plan_sha256") != actual):
            raise ValueError(f"Model plan audit or hash mismatch: {path}")
    elif audit.get("plan_sha256") != expected_plan:
        raise ValueError(f"Plan provenance mismatch: {path}")
    delegation = read_json(path / "delegations.json")
    if delegation.get("paper_id") != paper:
        raise ValueError(f"Wrong paper: {path}")
    owners = {t["engineer_id"] for t in delegation["delegation_plan"]["first_round"]["tasks"]}
    if owners != {f"engineer_{index}" for index in range(1, 9)}:
        raise ValueError(f"Incorrect roster: {path}")
    return archive


def score(path, paper_data, paper, expected_plan, expected_nodes):
    archive = completed_candidate(path, paper, expected_plan)
    if archive is None:
        return {"score": None, "storm_score": None}
    output = path / "sonnet46_code_dev.json"
    receipt = path / "sonnet46_code_dev_receipt.json"
    judge_runner = Path(__file__).resolve().parents[2] / "judge/judge_runner.py"
    rubric = paper_data / "papers" / paper / "rubric.json"
    with tarfile.open(archive) as package:
        try:
            has_reproduce_script = package.getmember("submission/reproduce.sh").isfile()
        except KeyError:
            has_reproduce_script = False
    with archive.open("rb") as handle:
        archive_hash = hashlib.file_digest(handle, "sha256").hexdigest()
    identity = {"judge": MODEL, "judge_type": "simple", "mode": "Code-Dev",
                "max_depth": 999, "archive_sha256": archive_hash,
                "rubric_sha256": hashlib.sha256(rubric.read_bytes()).hexdigest()}
    if expected_plan is None:
        identity["model_plan_sha256"] = hashlib.sha256((path / "delegations.json").read_bytes()).hexdigest()
    else:
        identity["fixed_plan_sha256"] = expected_plan
    archive_manifest = archive.with_name("code_dev_archive_manifest.json")
    archive_was_git_cleaned = False
    if archive_manifest.is_file():
        provenance = read_json(archive_manifest)
        if (provenance["filtered_archive_sha256"] != archive_hash
                or provenance["filtered_archive_bytes"] != archive.stat().st_size
                or provenance["max_regular_file_bytes"] != 10 * 1024 * 1024):
            raise ValueError(f"Filtered archive provenance mismatch: {archive_manifest}")
        identity["source_archive_sha256"] = provenance["source_archive_sha256"]
        identity["source_archive_bytes"] = provenance["source_archive_bytes"]
        archive_was_git_cleaned = provenance.get("git_cleaned") is True
        if archive_was_git_cleaned:
            has_reproduce_script = provenance["reproduce_script_present"]
    if output.is_file() and receipt.is_file():
        if read_json(receipt) != identity:
            raise ValueError(f"Stale score provenance: {output}")
    else:
        if not (os.environ.get("STORM_JUDGE_AMD_SUBSCRIPTION_KEY") or os.environ.get("JUDGE_API_KEY")):
            return {"score": None, "storm_score": None, "reproduce_script_present": has_reproduce_script}
        with tempfile.TemporaryDirectory(prefix="paperbench-judge-") as directory:
            scratch = Path(directory)
            omitted_links = []

            def submission_data_filter(member, destination):
                try:
                    return tarfile.data_filter(member, destination)
                except (tarfile.AbsoluteLinkError, tarfile.LinkOutsideDestinationError):
                    if not member.issym():
                        raise
                    omitted_links.append({"path": member.name, "target": member.linkname})
                    return None

            with tarfile.open(archive) as package:
                package.extractall(scratch, filter=submission_data_filter)
            if omitted_links:
                (path / "sonnet46_omitted_external_symlinks.json").write_text(
                    json.dumps({"archive_sha256": archive_hash, "links": omitted_links}, indent=2) + "\n"
                )
            submission = scratch / "submission"
            if not archive_was_git_cleaned:
                subprocess.run(["git", "clean", "-fdx"], cwd=submission, check=True, capture_output=True)
            for file in submission.rglob("*"):
                if file.is_file() and not file.is_symlink() and file.stat().st_size > 10 * 1024 * 1024:
                    file.unlink()
            temporary = scratch / "score.json"
            timeout = int(os.environ.get("STORM_PAPERBENCH_JUDGE_TIMEOUT_SECONDS", "3600"))
            if timeout <= 0:
                raise ValueError("STORM_PAPERBENCH_JUDGE_TIMEOUT_SECONDS must be positive")
            with (path / "sonnet46_judge.log").open("w") as log:
                subprocess.run([
                    sys.executable, str(judge_runner),
                    f"--submission_path={submission}", f"--paper_id={paper}",
                    f"--data_dir={paper_data}", f"--result_file={temporary}",
                    "--judge_type=simple", f"--judge_model={MODEL}", "--max_depth=999", "--code_dev=true",
                    f"--log_dir={path / 'sonnet46_judge_logs'}",
                ], check=True, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
            result = read_json(temporary)
            if not valid_score(result, expected_nodes):
                invalid = path / "sonnet46_code_dev_invalid.json"
                invalid.write_text(json.dumps(result, indent=2) + "\n")
                raise ValueError(f"Invalid judge response: {invalid}")
            output.write_text(json.dumps(result, indent=2) + "\n")
            receipt.write_text(json.dumps(identity, indent=2) + "\n")
    result = read_json(output)
    if not valid_score(result, expected_nodes):
        raise ValueError(f"Invalid judge response: {output}")
    return {"score": result["score"],
            "storm_score": result["score"] if has_reproduce_script else None,
            "reproduce_script_present": has_reproduce_script}


def valid_score(result, expected_nodes=None):
    value = result.get("score")
    num_nodes = result.get("num_nodes", 0)
    return (
        type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1
        and num_nodes > 0 and (expected_nodes is None or num_nodes == expected_nodes)
        and result.get("num_invalid_nodes") == 0
    )



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("paper")
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    lock = read_json(Path(__file__).with_name("inputs.lock.json"))
    task = lock["benchmarks"]["paperbench"][args.paper]
    result = score(args.attempt.resolve(), args.data.resolve(), args.paper,
                   task["plan_sha256"], task["code_dev_nodes"])
    print(json.dumps(result))
    if result["score"] is None:
        raise SystemExit("A complete submission and judge credentials are required")


if __name__ == "__main__":
    main()
