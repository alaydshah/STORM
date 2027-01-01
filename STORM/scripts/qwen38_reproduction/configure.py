from pathlib import Path
import sys

stage = Path(sys.argv[1])
file = stage / "launch_pr8.py"
text = file.read_text()

def replace_once(old, new):
    global text
    if text.count(old) != 1:
        raise ValueError(f"Unexpected launcher occurrence for {old!r}")
    text = text.replace(old, new)

replace_once("import json\n", "import json\nimport os\n")
replace_once("        research_rolling_tail_prefill=True,",
             '        research_target_ratio=8,\n        resident_cpu_history_staging_bytes=(4 if os.environ.get("QUALITY_PAPER") in ("lca-on-the-line", "lbcs") else 2) << 30,\n'
             "        research_old_prefix_refresh_slots=8,\n"
             "        research_rolling_tail_prefill=True,")
replace_once('    index = command.index("-c") + 1', '''    entrypoint = command.index("--entrypoint")
    stage = Path(__file__).resolve().parent
    command[entrypoint:entrypoint] = [
        "-v", f"{stage / 'stats-overlay'}:/rice-stats-overlay:ro",
        "-v", f"{stage / 'ratio.py'}:/rice-ratio.py:ro",
    ]
    index = command.index("-c") + 1''')
replace_once(" && python3 /rice-gfx950-tracker.py",
             ' && cp -R /rice-stats-overlay/. "$site/"'
             ' && python3 /rice-gfx950-tracker.py && python3 /rice-ratio.py "$site/"')
base_launcher = stage / "base/launch_piecewise.py"
base = base_launcher.read_text()
old = 'PYTHONHASHSEED="0", STORM_DELEGATION_MODE='
if base.count(old) != 1:
    raise ValueError("Unexpected harness hash seed setting")
base = base.replace(old, 'PYTHONHASHSEED=str(seed), STORM_DELEGATION_MODE=')
base = base.replace("import argparse\n", "import argparse\nfrom collections import defaultdict\nfrom hashlib import blake2s\n", 1)
needle = "    async def proxy(request):"
assert base.count(needle) == 1
base = base.replace(needle, "    ordinals = defaultdict(int)\n\n" + needle)
needle = '                payload.update(seed=seed, session_id=f"{run_id}:{owner}")'
assert base.count(needle) == 1
base = base.replace(needle, """                purpose = request.headers.get("X-Storm-Purpose", "agent")
                ordinal = ordinals[owner, purpose]
                ordinals[owner, purpose] += 1
                key = json.dumps([os.environ["QUALITY_PAPER"], seed, owner, purpose, ordinal])
                step_seed = int.from_bytes(blake2s(key.encode(), digest_size=4).digest(), "big")
                template = dict(payload.get("chat_template_kwargs") or {})
                template["enable_thinking"] = False
                payload.update(
                    seed=step_seed, session_id=f"{run_id}:{owner}",
                    temperature=1.0, top_p=0.95, top_k=20,
                    chat_template_kwargs=template,
                )""")
needle = '                    request_id=request_id, owner=owner, monotonic_ns=arrival_ns,'
assert base.count(needle) == 1
base = base.replace(needle, needle + "\n                    purpose=purpose, ordinal=ordinal, seed=step_seed,")
port_line = '    port, proxy_port = base_port + 2 * index, base_port + 2 * index + 1'
assert base.count(port_line) == 1
base = base.replace(port_line, '    base_port += 64 * (seed - 6)\n' + port_line)
compile(base, str(base_launcher), "exec")
base_launcher.write_text(base)
marker = "        return command"
assert text.count(marker) == 1
stock_flags = """        for flag in ("--max-num-batched-tokens", "--max-model-len"):
            value = "16384" if flag == "--max-num-batched-tokens" else "262144"
            if flag in command:
                command[command.index(flag) + 1] = value
            else:
                command.extend((flag, value))
        while "--no-enable-prefix-caching" in command:
            command.remove("--no-enable-prefix-caching")
        if "--enable-prefix-caching" not in command:
            command.append("--enable-prefix-caching")
"""
text = text.replace(marker, stock_flags + marker)
compile(text, str(file), "exec")
file.write_text(text)

memory = stage / "stats-overlay/vllm/agentic_kv/memory.py"
assert memory.read_text().count("if type(target) is not int or target <= 1:") == 1
