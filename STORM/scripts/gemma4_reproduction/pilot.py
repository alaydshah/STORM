"""Run one PaperBench arm on one of a three-GPU SPUR allocation's render nodes."""
import argparse
import ast
import json
import os
from pathlib import Path
import socket
import subprocess as sp
import sys
from threading import Event, Thread
import time
from urllib.request import urlopen
from uuid import uuid4

from aiohttp import ClientSession, ClientTimeout, web

PROFILE = Path(os.environ["GEMMA4_PROFILE"])
MODEL = "google/gemma-4-26B-A4B-it"
ARMS = ("stock", "shared")

def serve_proxy(host, port, backend, run_id, seed):
    from collections import Counter
    import hashlib
    ordinals=Counter()
    async def proxy(request):
        arrival_ns = time.monotonic_ns()
        kwargs = {"data": await request.read()}
        if request.method == "POST" and request.content_type == "application/json":
            payload = json.loads(kwargs["data"])
            if "messages" in payload:
                owner = request.headers.get("X-Storm-Agent-ID")
                if not owner:
                    raise web.HTTPBadRequest(reason="missing STORM agent identity")
                purpose=request.headers.get('X-Storm-Purpose','agent')
                ordinal=ordinals[owner,purpose]
                ordinals[owner,purpose]+=1
                key = f'{os.environ["GEMMA4_TASK"]}:{seed}:{owner}:{purpose}:{ordinal}'
                derived=int.from_bytes(hashlib.sha256(key.encode()).digest()[:4],'big') & 0x7fffffff
                epoch=int(request.headers.get("X-Storm-Recovery-Epoch","0"))
                suffix=f":recovery{epoch}" if epoch else ""
                payload.pop('logit_bias',None)
                payload.update(seed=derived, session_id=f"{run_id}:{owner}{suffix}",cache_salt=run_id+suffix,temperature=1.0,top_p=0.95,top_k=64,chat_template_kwargs=dict(enable_thinking=False))
                print('EPOCH',owner,epoch,flush=True)
                if purpose=='agent':print('STATE174',owner,'[PB174 STATE]' in str(payload['messages'][-1]),flush=True)
                print('PARAM',key,derived,payload.get('max_tokens',payload.get('max_completion_tokens')),flush=True)
                request_id = uuid4().hex
                kwargs["headers"] = {"X-Request-Id": request_id}
                print("PAPERBENCH_REQUEST " + json.dumps(dict(
                    request_id=request_id, owner=owner, monotonic_ns=arrival_ns,
                )), flush=True)
            del kwargs["data"]
            kwargs["json"] = payload
        async with request.app["client"].request(
            request.method, backend + request.path_qs, **kwargs
        ) as upstream:
            print("STATUS",upstream.status,flush=True)
            reply = web.StreamResponse(status=upstream.status, headers={
                "Content-Type": upstream.headers.get("Content-Type", "application/octet-stream")
            })
            await reply.prepare(request)
            async for block in upstream.content.iter_any():
                await reply.write(block)
            return reply

    async def client(app):
        async with ClientSession(timeout=ClientTimeout(total=2000)) as session:
            app["client"] = session
            yield

    app = web.Application(client_max_size=64 << 20)
    app.cleanup_ctx.append(client)
    app.router.add_route("*", "/{path:.*}", proxy)
    web.run_app(app, host=host, port=port, print=None)


def render_nodes(expected):
    devices = []
    for path in sorted(Path("/dev/dri").glob("renderD*")):
        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            continue
        os.close(fd)
        devices.append(path)
    if len(devices) != expected:
        raise RuntimeError(f"Expected exactly {expected} allocated render nodes, found {devices}")
    return devices


def serving_command(arm, host, port, gpu, name, job, seed, cpus):
    root=Path(os.environ['root'])
    uuid=(Path('/sys/class/drm')/gpu.name/'device/unique_id').read_text().strip()
    if not uuid:
        raise RuntimeError(f"Missing ROCm device identity for {gpu}")
    assert int((Path('/sys/class/drm')/gpu.name/'device/mem_info_vram_used').read_text())<1073741824
    cache=root/name
    cache.mkdir(exist_ok=True)
    cmd=['docker','run','-d','--name',name,'--label',f'spur_job_id={job}','--network','bridge','-p',f'{host}:{port}:8103','--shm-size','16g','--device','/dev/kfd','--device',str(gpu),'--group-add','video','--cpuset-cpus',cpus,'-v',f'{root}/api:/src:ro','-v',f'{os.environ["GEMMA4_MODEL_DIR"]}:/model:ro','-v',f'{cache}:/task','-w','/src']
    for k,v in dict(ROCR_VISIBLE_DEVICES='GPU-'+uuid,HOME='/task',TMPDIR='/task',HF_HUB_OFFLINE=1,GEMMA4_MODEL='/model',GEMMA4_TOKENIZER='/model',VLLM_ROOT='/src',PYTHONPATH='/src',PYTHONDONTWRITEBYTECODE=1,PYTORCH_ROCM_ARCH='gfx950',BANK=int(arm=='shared'),G4_PIECEWISE=1,G4_AUDIT_PUBLICATION=1,HOT_BYTES=1073741824).items():
        cmd.extend(['-e',f'{k}={v}'])
    return cmd+['--entrypoint','python','vllm/vllm-openai-rocm:v0.30.0','serve.py','--seed',str(seed),'--chat-template','/model/chat_template.jinja','--enable-auto-tool-choice','--tool-call-parser','gemma4','--reasoning-parser','gemma4','--default-chat-template-kwargs','{"enable_thinking":false}']


def wait_ready(url, name):
    for _ in range(360):
        try:
            with urlopen(url + "/v1/models", timeout=3) as response:
                if MODEL in {model["id"] for model in json.load(response)["data"]}:
                    return
        except OSError:
            pass
        if sp.check_output(["docker", "inspect", "-f", "{{.State.Running}}", name], text=True).strip() != "true":
            raise RuntimeError(f"{name} exited during startup")
        time.sleep(5)
    raise TimeoutError(f"{name} failed readiness")


def start_server(command, endpoint, name, output):
    for attempt in (1, 2):
        sp.run(command, check=True)
        try:
            wait_ready(endpoint, name)
            return
        except RuntimeError:
            logs = sp.run(["docker", "logs", name], stdout=sp.PIPE, stderr=sp.STDOUT, check=False).stdout
            (output / f"server.startup-{attempt}.log").write_bytes(logs)
            if attempt == 2 or b"Memory access fault by GPU" not in logs:
                raise
            sp.run(["docker", "rename", name, f"{name}-startup-fault"], check=True)


def run_controller(args, env, log, cwd, job, run_id, cpus):
    if cpus is None:
        return sp.run(args, cwd=cwd, env=env, stdout=log, stderr=sp.STDOUT).returncode
    with sp.Popen(args, cwd=cwd, env=env, stdout=log, stderr=sp.STDOUT) as controller:
        while controller.poll() is None:
            containers = sp.check_output([
                "docker", "ps", "-q", "--filter", f"label=spur_job_id={job}",
                "--filter", "name=agent-server",
            ], text=True).split()
            for container in containers:
                inspected = sp.run([
                    "docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", container,
                ], text=True, capture_output=True)
                if inspected.returncode == 0 and f"STORM_RUN_ID={run_id}" in inspected.stdout.splitlines():
                    sp.run(["docker", "update", "--cpuset-cpus", cpus, container], check=True)
                    return controller.wait()
            time.sleep(2)
        return controller.returncode


def sample_gpu_memory(gpu, output, stop):
    usage = Path("/sys/class/drm") / gpu.name / "device/mem_info_vram_used"
    with output.open("w", buffering=1) as log:
        while not stop.is_set():
            try:
                size = int(usage.read_text())
            except (OSError, ValueError) as exc:
                log.write(json.dumps({"error": str(exc)}) + "\n")
                return
            log.write(json.dumps({"monotonic_ns": time.monotonic_ns(), "vram_bytes": size}) + "\n")
            stop.wait(0.2)


def run_arm(bundle, arm, image, single_gpu):
    allocation_arms = (
        (arm,) if single_gpu
        else tuple(os.environ.get("STORM_PAPERBENCH_ARMS", ",".join(ARMS)).split(","))
    )
    if len(set(allocation_arms)) != len(allocation_arms) or set(allocation_arms) - set(ARMS):
        raise ValueError(f"Invalid allocation arms {allocation_arms}")
    index = allocation_arms.index(arm)
    gpu_count = len(allocation_arms)
    assigned_gpu = os.environ.get("STORM_PAPERBENCH_GPU_INDEX")
    if assigned_gpu is not None:
        if not single_gpu:
            raise ValueError("A GPU index requires selecting one arm per launcher")
        index = int(assigned_gpu)
        gpu_count = int(os.environ["STORM_PAPERBENCH_GPU_COUNT"])
        if not 0 <= index < gpu_count:
            raise ValueError("Assigned GPU index is outside the allocation")
    manifest = json.loads((bundle / "experiment.json").read_text())
    seed = manifest["request_seed"]
    if type(seed) is not int or seed < 0:
        raise ValueError("The experiment must specify a nonnegative integer request seed")
    papers = manifest["papers"]
    requested_paper = os.environ.get("STORM_PAPERBENCH_PAPER_ONLY")
    if requested_paper:
        if requested_paper not in papers:
            raise ValueError(f"Paper is outside the experiment: {requested_paper}")
        papers = [requested_paper]
    allocated = sorted(os.sched_getaffinity(0))
    if len(allocated) != 10 * gpu_count:
        raise RuntimeError(f"Expected {10 * gpu_count} allocated CPUs, found {len(allocated)}")
    cpus = ",".join(str(cpu) for cpu in allocated[index * 10 : (index + 1) * 10])
    if os.environ.get("STORM_PAPERBENCH_PIN_CPUS", "1") == "0":
        cpus = None
    job = os.environ.get("SLURM_JOB_ID") or os.environ.get("SPUR_JOB_ID")
    if not job:
        raise RuntimeError("Run inside the allocated SPUR job")
    variant = os.environ.get("STORM_PAPERBENCH_RUN_VARIANT", "")
    name = f"storm-pb-{job}-{arm}" + (f"-{variant}" if variant else "")
    output = bundle / "runs" / arm
    output.mkdir(parents=True, exist_ok=True)
    attempt = f".{job}" if single_gpu else ""
    gpu = render_nodes(gpu_count)[index]
    host = sp.check_output(
        ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"],
        text=True,
    ).strip()
    base_port = int(os.environ.get("STORM_PAPERBENCH_PORT_BASE", str(29000 + 100 * seed)))
    import errno
    for offset in range(0,512,8):
        port=base_port+offset+2*index
        proxy_port=port+1
        try:
            with socket.socket() as backend, socket.socket() as proxy:
                backend.bind((host,port))
                proxy.bind((host,proxy_port))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:raise
            continue
        break
    else:raise RuntimeError('No available port pair')
    endpoint = f"http://{host}:{port}"
    command = serving_command(arm, host, port, gpu, name, job, seed, cpus)
    (output / f"serving_args{attempt}.json").write_text(json.dumps(command, indent=2) + "\n")
    memory_stop = Event()
    memory_thread = None
    log_follower = None
    try:
        start_server(command, endpoint, name, output)
        if os.environ.get("STORM_PAPERBENCH_LAYER_BENCHMARK") == "1":
            with (output / f"server{attempt}.live.log").open("w") as log:
                log_follower = sp.Popen(
                    ["docker", "logs", "--follow", name], stdout=log, stderr=sp.STDOUT
                )
            memory_thread = Thread(
                target=sample_gpu_memory,
                args=(gpu, output / f"gpu-memory{attempt}.jsonl", memory_stop),
                daemon=True,
            )
            memory_thread.start()
        env = os.environ.copy()
        for node in ast.parse((PROFILE / "v726_profile.py").read_text()).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "RUNTIME":
                env.update(ast.literal_eval(node.value))
        context_limit=262144
        threshold=context_limit*3//4
        settings={f"STORM_{role}_CONDENSER_MAX_TOKENS":str(threshold)
                  for role in ("MANAGER","SUBAGENT")}
        env.update(settings)
        (output / "condenser.json").write_text(json.dumps(dict(context_limit=context_limit,**settings),indent=2))
        print("CONDENSER",settings,flush=True)
        for variable in ("PB184_PAPER", "STORM_PAPERBENCH_FIXED_PLAN_FILE",
                         "STORM_FORCE_FIRST_ROUND_WORKERS", "STORM_COMMIT0_FUNCTION_SCOPE_FILE",
                         "STORM_OPTIMIZATION_SUBSET_FILE", "STORM_WORKER_POLICY_FILE"):
            env.pop(variable, None)
        is_paper = os.environ["GEMMA4_BENCHMARK"] == "paperbench"
        mode = "manager" if is_paper else "file_proportional"
        env.update(
            PYTHONHASHSEED="0", STORM_DELEGATION_MODE=mode, STORM_SERVER_IMAGE=image,
            STORM_WORKER_PROMPT_VARIANT="baseline",
            STORM_TASK_ROOT=str(bundle), MS_ENABLE="1", ENABLE_GPU="0", LLM_API_KEY="EMPTY",
            LLM_MODEL=f"openai/{MODEL}", LLM_BASE_URL=f"http://{host}:{proxy_port}/v1",
            SDK_SOURCE_DIR=os.environ["GEMMA4_SDK"], OPENHANDS_SUPPRESS_BANNER="1",
        )
        wait_timeout = os.environ.get("STORM_PAPERBENCH_WORKER_WAIT_TIMEOUT")
        if wait_timeout is not None:
            env["STORM_WORKER_WAIT_TIMEOUT"] = wait_timeout
        stop_timeout = os.environ.get("STORM_PAPERBENCH_WORKER_STOP_TIMEOUT")
        if stop_timeout is not None:
            env["STORM_WORKER_STOP_TIMEOUT"] = stop_timeout
        for paper in papers:
            run_id = f"{name}-{paper}"
            out = output / paper
            out.mkdir()
            task_type = "paperbench" if is_paper else "commit0"
            env.update(STORM_RUN_ID=run_id, STORM_RESOURCE_OWNER=run_id,
                       STORM_TASK_ID=f"{task_type}:{paper}")
            plan = bundle / "plans" / f"{paper}.json"
            env["C178_PLAN"] = str(plan)
            if is_paper:
                env.update(STORM_PAPERBENCH_FIXED_PLAN_FILE=str(plan),
                           PB184_PAPER=os.environ["GEMMA4_PAPER_TAG"])
                worker_count = 8
                task_args = [f"--paper_id={paper}", f"--paperbench_dir={bundle / 'data'}",
                             "--code_dev=true", "--test_max_depth=999",
                             "--judge_model=claude-sonnet-4-6"]
            else:
                worker_count = json.loads(plan.read_text())["delegation_plan"]["first_round"]["num_agents"]
                env.update(STORM_FORCE_FIRST_ROUND_WORKERS=str(worker_count),
                           STORM_COMMIT0_FUNCTION_SCOPE_FILE=str(plan.with_suffix(".scope")),
                           STORM_COMMIT0_MIRROR_ROOT=str(bundle / "starters"))
                task_args = [f"--repo={paper}", f"--dataset_path={PROFILE / 'dataset'}"]
            with (out / "seed-proxy.log").open("w") as proxy_log, (out / "rollout.log").open("w") as log:
                proxy = sp.Popen(
                    [sys.executable, __file__, "proxy", host, str(proxy_port), endpoint, run_id, str(seed)],
                    stdout=proxy_log, stderr=sp.STDOUT,
                )
                try:
                    for _ in range(30):
                        try:
                            with urlopen(env["LLM_BASE_URL"] + "/models", timeout=2):
                                break
                        except OSError:
                            if proxy.poll() is not None:
                                raise RuntimeError("Request seed proxy exited")
                            time.sleep(1)
                    else:
                        raise TimeoutError("Request seed proxy readiness")
                    returncode = run_controller([
                        sys.executable, "-u", "run_infer.py", f"--task={task_type}", *task_args,
                        f"--max_subagents={worker_count}", "--max_iterations=50",
                        "--sub_iterations=80", "--rounds_of_chat=2",
                        f"--run_id={run_id}", f"--output_dir={out}",
                    ], env, log, bundle / "source", job, run_id, cpus)
                    (out / "rollout.exit").write_text(f"{returncode}\n")
                finally:
                    proxy.terminate()
                    proxy.wait()
    finally:
        memory_stop.set()
        if memory_thread is not None:
            memory_thread.join()
        if log_follower is not None:
            log_follower.terminate()
            log_follower.wait()
        try:
            with urlopen(endpoint + "/metrics", timeout=5) as response:
                (output / f"final{attempt}.metrics").write_bytes(response.read())
        except OSError:
            pass
        with (output / f"server{attempt}.log").open("w") as log:
            sp.run(["docker", "logs", name], stdout=log, stderr=sp.STDOUT)
        sp.run(["docker", "stop", name], check=False)


if __name__ == "__main__":
    if sys.argv[1:2] == ["proxy"]:
        serve_proxy(sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5], int(sys.argv[6]))
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("bundle", type=Path)
        parser.add_argument("arm", choices=ARMS)
        parser.add_argument("--image", default="agent-server:storm-paperbench-v726")
        parser.add_argument("--single-gpu", action="store_true")
        options = parser.parse_args()
        run_arm(options.bundle.resolve(), options.arm, options.image, options.single_gpu)
