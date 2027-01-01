"""Verify frozen benchmark inputs before assembling the experiment."""
import hashlib
import json
import os
from pathlib import Path
import sys


def verify(path, expected):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    actual = digest.hexdigest()
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {path}: {actual} != {expected}")


def main():
    reference, profile, plans = map(Path, sys.argv[1:4])
    benchmark, task = sys.argv[4:]
    code = Path(__file__).resolve().parent
    lock = json.loads((code / "inputs.lock.json").read_text())
    task_lock = lock["benchmarks"][benchmark][task]
    for key, root in (("reference", reference), ("profile", profile)):
        for name, digest in lock[key].items():
            verify(root / name, digest)
    for name, digest in lock["vllm"]["research_patches"].items():
        verify(code / name, digest)
    verify(plans / f"{task}.json", task_lock["plan_sha256"])
    if benchmark == "paperbench":
        root = Path(os.environ["QWEN38_PAPER_DATA"])
        for name, digest in task_lock["inputs"].items():
            verify(root / name, digest)
    else:
        manifest_path = Path(os.environ["QWEN38_COMMIT0_SUITE"])
        verify(manifest_path, lock["commit0_lite_suite_sha256"])
        suite = json.loads(manifest_path.read_text())
        (row,) = [row for row in suite["tasks"] if row["repo"].split("/")[-1] == task]
        if row["base_commit"] != task_lock["starter_commit"]:
            raise ValueError(f"Starter commit mismatch for {task}")


if __name__ == "__main__":
    main()
