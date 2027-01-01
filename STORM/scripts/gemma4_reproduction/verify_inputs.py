"""Verify the selected frozen plan and benchmark scoring inputs."""
import hashlib
import json
from pathlib import Path
import sys


def verify(path, digest):
    with path.open("rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual != digest:
        raise ValueError(f"{path}: SHA-256 {actual} does not match {digest}")


def main():
    benchmark, task, folder = sys.argv[1:]
    lock = json.loads(Path(__file__).with_name("inputs.lock.json").read_text())
    item = lock[benchmark][task]
    root = Path(folder)
    tag = item["tag"]
    if benchmark == "paperbench":
        verify(root / tag / "plans" / f"{task}.json", item["plan_sha256"])
        verify(root / tag / "data/papers" / task / "rubric.json", item["rubric_sha256"])
    else:
        verify(root / "plans" / f"{task}.json", item["plan_sha256"])
        verify(root / "plans" / f"{task}.scope", item["scope_sha256"])
        verify(root / "repos.json", lock["commit0_task_manifest_sha256"])
        repos = json.loads((root / "repos.json").read_text())
        if repos[task]["base_commit"] != item["starter_commit"]:
            raise ValueError(f"Incorrect starter commit for {task}")
    for name, digest in lock["harness_files"][benchmark].items():
        verify(root / name, digest)
    if not (root / "source/run_infer.py").is_file():
        raise ValueError(f"Missing staged controller under {root / 'source'}")
    print(tag)


if __name__ == "__main__":
    main()
