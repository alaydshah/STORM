"""Adapt the pinned Crusoe launcher to DCCS without changing the serving overlay."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys

stage, root, model = map(Path, sys.argv[1:])
matched_mtp = os.environ.get("STORM_PAPERBENCH_MATCHED_MTP3") == "1"
base = stage / "base"
manifest = json.loads((base / "experiment.json").read_text())
assert sorted(manifest["papers"]) == ["ftrl", "rice"]
for relative, expected in json.loads((base / "input_sha256.json").read_text()).items():
    assert sha256((base / "data" / relative).read_bytes()).hexdigest() == expected, relative
launcher = base / "launch_piecewise.py"
source = launcher.read_text()
if os.environ.get("STORM_PAPERBENCH_MODEL_PLAN") == "1":
    fixed_env = '                STORM_PAPERBENCH_FIXED_PLAN_FILE=str(bundle / "plans" / f"{paper}.json"),\n'
    assert source.count(fixed_env) == 1
    source = source.replace(fixed_env, "")
    before_proxy = '            with (out / "seed-proxy.log").open'
    assert source.count(before_proxy) == 1
    source = source.replace(before_proxy,
        '            env.pop("STORM_PAPERBENCH_FIXED_PLAN_FILE", None)\n' + before_proxy)
    for name in ("core/manager.py", "run_infer.py"):
        shutil.copyfile(root / "model-plan-source" / name, stage / "source" / name)
for old, new in {
    "/shared_nfs/shangao/simpy-three-v726-407127": stage / "reference",
    "/shared_nfs/shangao/cachetools-three-v726-20261210": stage / "profile",
    "/shared_nfs/shangao/storm-kv-diagnostics/qwen38-cache": model,
    "/mnt/m2m_nobackup": stage / "cache",
}.items():
    assert old in source, old
    source = source.replace(old, str(new))
ports = "    port, proxy_port = base_port + 2 * index, base_port + 2 * index + 1"
assert source.count(ports) == 1
port_probe = """    for candidate_port in (port, proxy_port):
        with socket.socket() as sock:
            sock.bind((host, candidate_port))
"""
fallback = """    try:
        for candidate_port in (port, proxy_port):
            with socket.socket() as sock:
                sock.bind((host, candidate_port))
    except OSError as exc:
        from errno import EADDRINUSE

        if exc.errno != EADDRINUSE:
            raise
        with socket.socket() as server_probe, socket.socket() as proxy_probe:
            server_probe.bind((host, 0))
            proxy_probe.bind((host, 0))
            port = server_probe.getsockname()[1]
            proxy_port = proxy_probe.getsockname()[1]
        print(f"Configured port is in use; using serving/proxy ports {port}/{proxy_port}",
              flush=True)
"""
assert source.count(port_probe) == 1
source = source.replace(port_probe, fallback, 1)
compile(source, str(launcher), "exec")
launcher.write_text(source)
(stage / "reference/software-agent-sdk").symlink_to(stage / "software-agent-sdk", target_is_directory=True)

mtp_launcher = stage / "launch_pr8.py"
source = mtp_launcher.read_text()
for helper in ("node_local_archive.py", "filter_judge_archive.py"):
    shutil.copyfile(Path(__file__).with_name(helper), stage / helper)
source = source.replace(
    "launcher.serving_command = serving_command",
    "from node_local_archive import wrap\n"
    "launcher.run_controller = wrap(launcher.run_controller)\n"
    "launcher.serving_command = serving_command",
    1,
)
for old, new in {
    "/shared_nfs/shangao/storm-paperbench-hip-prefill-rice.fuTAKF": str(base),
    "/shared_nfs/shangao/storm-paperbench-rice-pr8-4a88eeabb/overlay": str(stage / "pr8-overlay"),
    'p.add_argument("arm", choices=("shared",))': 'p.add_argument("arm", choices=("stock", "shared"))',
}.items():
    assert old in source, old
    source = source.replace(old, new)
anchor = "    config_index = command.index"
assert anchor in source
source = source.replace(anchor, '''    # DCCS stages the same pinned weights as an HF local directory.
    command[command.index("--model") + 1] = "/model-cache"
    if args[0] == "stock":
        command[command.index("--block-size") + 1] = "832"
        return command
''' + anchor, 1)
if matched_mtp:
    stock = '''    if args[0] == "stock":
        command[command.index("--block-size") + 1] = "832"
        return command
'''
    assert source.count(stock) == 1
    source = source.replace(stock, '''    if args[0] == "stock":
        image = command.index(launcher.STOCK_IMAGE)
        command[image:image] = [
            "-e", "VLLM_USE_V2_MODEL_RUNNER=1", "-e", "VLLM_ROCM_USE_AITER=1",
        ]
        command[command.index("--block-size") + 1] = "832"
        command[command.index("--max-num-seqs") + 1] = "16"
        command[command.index("--compilation-config") + 1] = json.dumps(dict(
            mode=3, cudagraph_mode="PIECEWISE",
            cudagraph_capture_sizes=launcher.CAPTURE_SIZES,
        ))
        command.extend(("--language-model-only", "--mamba-block-size", "832",
                        "--long-prefill-token-threshold", "0",
                        "--speculative-config", json.dumps(dict(
            method="mtp", num_speculative_tokens=3, rejection_sample_method="standard",
        ))))
        assert "--kv-transfer-config" not in command
        return command
''', 1)
    source = source.replace(
        '    config_index = command.index("--kv-transfer-config")',
        '    command[command.index("vllm/vllm-openai-rocm:v0.30.0")] = launcher.STOCK_IMAGE\n'
        '    config_index = command.index("--kv-transfer-config")',
        1,
    )
mtp_launcher.write_text(source)
