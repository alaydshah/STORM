"""Publish a rollout and check its actual serving configuration and artifacts."""
import json
from pathlib import Path
import shutil
import sys


scratch, output = map(Path, sys.argv[1:3])
benchmark, task, arm, launcher_rc = sys.argv[3:]
run = scratch / task
for source in (scratch, run):
    if source.is_dir():
        for path in source.iterdir():
            if path.is_file() and not path.is_symlink():
                shutil.copyfile(path, output / path.name)

if launcher_rc != "0" or not (run / "rollout.exit").is_file():
    sys.exit("Launcher or rollout failed, see the archived logs")
if (run / "rollout.exit").read_text().strip() != "0":
    sys.exit("Controller failed, see the archived logs")
(serving_args,) = output.glob("serving_args*.json")
command = json.loads(serving_args.read_text())
lock = json.loads(Path(__file__).with_name("inputs.lock.json").read_text())
for option, expected in (("--dtype", "bfloat16"), ("--block-size", "832")):
    if command[command.index(option) + 1] != expected:
        sys.exit(f"Unexpected {option} in {serving_args}")
if lock["vllm"]["image"] not in command:
    sys.exit("Unexpected vLLM base image")
spec = json.loads(command[command.index("--speculative-config") + 1])
if (spec["method"], spec["num_speculative_tokens"], spec["rejection_sample_method"]) != ("mtp", 3, "standard"):
    sys.exit("Unexpected speculative decoding settings")
if arm == "stock":
    if "--kv-transfer-config" in command or "--enable-prefix-caching" not in command:
        sys.exit("Expected Stock with native prefix caching")
else:
    config = json.loads(command[command.index("--kv-transfer-config") + 1])
    if config["kv_connector_extra_config"]["research_target_ratio"] != int(arm[1:]):
        sys.exit(f"Unexpected compression ratio in {serving_args}")
if benchmark == "paperbench":
    submission = run / "final_submission"
    if not (submission / "submission.tar.gz").is_file():
        sys.exit("Missing PaperBench submission")
    shutil.copytree(submission, output / "final_submission")
else:
    report = json.loads((output / "report.json").read_text())
    if not isinstance(report.get("summary"), dict):
        sys.exit("Missing Commit0-Lite pytest summary")
(output / "complete").touch()
