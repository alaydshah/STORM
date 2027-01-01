#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 4 ]]; then
    echo "Usage: $0 {paperbench|commit0-lite} TASK SEED {stock|r6|r8|r10}" >&2
    exit 2
fi
benchmark=$1 task=$2 seed=$3 arm=$4
[[ "$task" =~ ^[a-z0-9_-]+$ && "$seed" =~ ^[3-7]$ ]]
case "$benchmark" in paperbench|commit0-lite) ;; *) exit 2 ;; esac
case "$arm" in stock|r6|r8|r10) ;; *) exit 2 ;; esac
code=$(cd "$(dirname "$0")" && pwd)
reference=$(cd "${QWEN38_REFERENCE:?Set the reference artifact directory}" && pwd)
profile=$(cd "${QWEN38_PROFILE:?Set the experiment artifact directory}" && pwd)
plans=$(cd "${QWEN38_PLANS:?Set the frozen plans directory}" && pwd)
model=$(realpath -m "${QWEN38_MODEL_DIR:?Set the node-local model directory}")
output_root=$(realpath -m "${QWEN38_OUTPUT:?Set the result directory}")
job=${SLURM_JOB_ID:-}
if [[ ${QWEN38_CHECK_ONLY:-0} != 1 && ! "$job" =~ ^[0-9]+$ ]]; then
    echo "Use a Slurm step with one MI355X GPU and ten CPUs" >&2
    exit 2
fi
stage=$(mktemp -d "${QWEN38_SCRATCH:-/tmp}/storm-qwen38.XXXXXX")
stock_image=docker.io/vllm/vllm-openai-rocm@sha256:2e7da1ad1c66836802072588adea75f9f4991da5f9545b4318e91d422c22ce6a
uv_image=ghcr.io/astral-sh/uv:0.11.6

cleanup() {
    local status=$?
    trap - EXIT
    if [[ -d "$stage/cache" ]]; then
        docker run --rm --pull=never --network none --user 0:0 \
            --mount "type=bind,source=$stage/cache,target=/storm-cache" \
            --entrypoint /bin/chown "$stock_image" -R "$(id -u):$(id -g)" /storm-cache \
            || echo "Could not restore ownership of $stage/cache" >&2
    fi
    rm -rf -- "$stage" || echo "Check node-local scratch $stage" >&2
    exit "$status"
}
trap cleanup EXIT
export TMPDIR="$stage/tmp" PYTHONPYCACHEPREFIX="$stage/pyc"
mkdir -p "$TMPDIR"
export STORM_PAPERBENCH_GPU_COUNT=1 STORM_PAPERBENCH_MATCHED_MTP3=1 STORM_PAPERBENCH_MODEL_PLAN=1
unset STORM_PAPERBENCH_FULL_SUITE STORM_PAPERBENCH_PLAN_ONLY STORM_PAPERBENCH_FIXED_PLAN_FILE
unset STORM_PAPERBENCH_RETRY_QUEUES STORM_FRE_REPAIR_RERUN STORM_STOCK_TRACE_PATH COMMIT0_RETEST_PATCH
export STORM_PAPERBENCH_SHARED_EMA_TRIAL=compact STORM_PAPERBENCH_LIVE_SCORES=1
export STORM_PAPERBENCH_SAVE_LANES=4 STORM_PAPERBENCH_LAYER_PIPELINE=1 STORM_PAPERBENCH_LAYER_BENCHMARK=1
export STORM_PAPERBENCH_FORCE_PUBLICATION=1 STORM_PAPERBENCH_PUBLICATION_FAILURE=native
export STORM_PAPERBENCH_BANK_CAPACITY=4096 STORM_PAPERBENCH_SHARED_SUFFIX_TOKENS=16384
export STORM_PAPERBENCH_WORKER_WAIT_TIMEOUT=7200 STORM_PAPERBENCH_WORKER_STOP_TIMEOUT=120
export STORM_PAPERBENCH_PORT_BASE=$((16000 + 256 * (${job:-0} % 60)))

python3 "$code/verify_inputs.py" "$reference" "$profile" "$plans" "$benchmark" "$task"
tar -xzf "$reference/input.tar.gz" -C "$stage"
tar -xzf "$reference/compat-profile.tar.gz" -C "$stage/profile"
tar -xzf "$profile/crusoe-overlay.tgz" -C "$stage"
cp "$reference/hip-prefill-overrides.json" "$stage/base/"
cp "$reference/worker-stop-fix-dec21/"{experiment_runtime,subagent}.py "$stage/source/core/"

python3 "$code/prepare.py" "$stage" "$profile" "$model"
bundle="$stage/bundle"
mkdir -p "$bundle/plans"
ln -s "$plans/$task.json" "$bundle/plans/$task.json"
if [[ "$benchmark" == paperbench ]]; then
    mkdir "$bundle/data"
    ln -s "$(realpath "${QWEN38_PAPER_DATA:?Set the PaperBench data directory}")/papers" "$bundle/data/papers"
    python3 "$code/install_harness.py" "$stage" "$bundle/plans"
    cp "$code/fre_collect.py" "$stage/source/core/"
else
    ln -s "$stage/base/data" "$bundle/data"
    ln -s "$(realpath "${QWEN38_COMMIT0_SUITE:?Set the frozen Commit0-Lite suite JSON}")" \
        "$bundle/data/commit0-suite.json"
    python3 "$code/install_commit0.py" "$stage" "$bundle" "$code"
fi
python3 "$code/test_harness.py" "$stage/source" "$bundle/plans"
python3 "$code/install_guarded_pause.py" "$stage"
python3 "$code/test_guarded_pause.py" \
    "$stage/software-agent-sdk/openhands-agent-server/openhands/agent_server/event_service.py"
if [[ ${QWEN38_TERMINAL_STOP:-0} == 1 ]]; then
    python3 "$code/install_terminal_run_stop.py" "$stage"
fi
python3 "$code/configure.py" "$stage"
launcher="$stage/launch_pr8.py"
if [[ "$arm" == r6 || "$arm" == r10 ]]; then
    python3 "$code/configure_ratios.py" "$stage"
    launcher="$stage/launch_$arm.py"
fi
path=vllm/agentic_kv/attention/plans.py
if [[ ! -e "$stage/mtp-overlay/$path" ]]; then
    mkdir -p "$stage/mtp-overlay/vllm/agentic_kv/attention"
    cp "$stage/pr8-overlay/$path" "$stage/mtp-overlay/$path"
fi
patch --batch --fuzz=0 -p1 -d "$stage/mtp-overlay" -i "$code/forge-metadata-h2d-backpressure.patch"
python3 "$code/check_forge_metadata_staging.py" "$stage/mtp-overlay/$path"
python3 "$code/fix_cpu_draft_publication.py" "$stage/mtp-overlay/vllm/agentic_kv"
if [[ ${QWEN38_CHECK_ONLY:-0} == 1 ]]; then
    printf 'Prepared %s %s seed %s %s\n' "$benchmark" "$task" "$seed" "$arm"
    exit 0
fi

output="$output_root/$benchmark/$task/seed$seed/$arm/attempt-$job"
mkdir -p "$(dirname "$output")"
mkdir "$output"
if ! docker image inspect "$stock_image" >/dev/null 2>&1; then docker pull "$stock_image"; fi
if ! docker image inspect "$uv_image" >/dev/null 2>&1; then docker pull "$uv_image"; fi
prepare_model() (
    local revision=1d4bf0f2ff6012fd82039f2fa52739d0dd7c60c0
    mkdir -p "$model"
    flock 8
    local stamp="$model/.storm-$revision"
    if [[ ! -f "$stamp" ]]; then
        docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
            -e HF_HOME=/model/.hf -v "$model:/model" --entrypoint hf "$stock_image" \
            download Qwen/Qwen3.8-27B --revision "$revision" --local-dir /model
        touch "$stamp"
    fi
    python3 - "$model" <<'PY'
import json, sys
from pathlib import Path
model = Path(sys.argv[1])
shards = set(json.loads((model / "model.safetensors.index.json").read_text())["weight_map"].values())
assert shards and all((model / shard).stat().st_size > 0 for shard in shards)
PY
) 8>"$model.lock"
mkdir -p "$(dirname "$model")"
prepare_model >"$output/model.log" 2>&1

export PATH="$stage:$PATH" UV_CACHE_DIR="$stage/uv-cache" UV_PYTHON_INSTALL_DIR="$stage/python"
cid=$(docker create "$uv_image" /uv)
docker cp "$cid:/uv" "$stage/uv"
docker rm "$cid"
cp "$stage/"{pyproject.toml,uv.lock} "$stage/source/"
"$stage/uv" sync --python 3.13 --project "$stage/source" --locked --no-install-project
export PYTHONPATH="$stage/base"

sdk="$stage/software-agent-sdk"
dockerfile="$sdk/openhands-agent-server/openhands/agent_server/docker/Dockerfile"
build_args=()
if [[ "$benchmark" == commit0-lite ]]; then
    build_args=(--build-arg "BASE_IMAGE=docker.io/wentingzhao/$task:v0")
fi
image_version=$(sha256sum "$code/inputs.lock.json" "$code/install_guarded_pause.py" \
    "$code/install_terminal_run_stop.py" "$code/paperbench_run_stop.py" | awk '{print $1}' | sha256sum | cut -c1-12)
image="agent-server:storm-qwen38-$image_version-${QWEN38_TERMINAL_STOP:-0}"
if [[ "$benchmark" == commit0-lite ]]; then image="$image-$task"; fi
(
    flock 8
    if ! docker image inspect "$image" >/dev/null 2>&1; then
        if docker buildx version >/dev/null 2>&1; then
            DOCKER_BUILDKIT=1 docker build --target source-minimal-storm \
                "${build_args[@]}" -f "$dockerfile" -t "$image" "$sdk"
        else
            sed -E 's/^RUN --mount=type=cache,[^ ]+ /RUN /' "$dockerfile" >"$stage/Dockerfile.legacy"
            DOCKER_BUILDKIT=0 docker build --target source-minimal-storm \
                "${build_args[@]}" -f "$stage/Dockerfile.legacy" -t "$image" "$sdk"
        fi
    fi
) 8>"${TMPDIR%/*/*}/storm-$image.lock" >"$output/task-image.log" 2>&1

ln -s "$stage/source" "$bundle/source"
printf '{"papers":["%s"],"request_seed":%s}\n' "$task" "$seed" >"$bundle/experiment.json"
variant=stock
if [[ "$arm" != stock ]]; then variant=shared; fi
rc=0
QUALITY_PAPER="$task" STORM_PAPERBENCH_PAPER_ONLY="$task" STORM_PAPERBENCH_GPU_INDEX=0 \
    STORM_PAPERBENCH_RUN_VARIANT="$task-$arm-seed$seed" \
    "$stage/source/.venv/bin/python" -u "$launcher" "$bundle" "$variant" --image "$image" \
    --single-gpu >"$output/launcher.log" 2>&1 || rc=$?
python3 "$code/publish.py" "$bundle/runs/$variant" "$output" "$benchmark" "$task" "$arm" "$rc"
