#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 4 ]] || { echo "Usage: $0 {paperbench|commit0-lite} TASK SEED {stock|r6|r8|r10}" >&2; exit 2; }
export GEMMA4_BENCHMARK=$1 GEMMA4_TASK=$2
benchmark=$1 task=$2 seed=$3 profile=$4
[[ "$task" =~ ^[a-z0-9-]+$ && "$seed" =~ ^[3-7]$ ]]
case "$profile" in stock|r6|r8|r10) ;; *) exit 2 ;; esac
code=$(cd "$(dirname "$0")" && pwd)
harness=$(realpath "${GEMMA4_HARNESS:?Set the prepared pb182 or pb184 harness root}")
python=${GEMMA4_PYTHON:?Set the controller Python executable}
export GEMMA4_PROFILE=$(realpath "${GEMMA4_PROFILE:?Set the v726 profile root}")
export GEMMA4_SDK=$(realpath "${GEMMA4_SDK:?Set the archived OpenHands SDK root}")
tag=$("$python" "$code/verify_inputs.py" "$benchmark" "$task" "$harness")
export GEMMA4_PAPER_TAG=$tag
case "$benchmark" in
    paperbench) inputs="$harness/$tag"; overlay="$inputs/overlay" ;;
    commit0-lite) inputs="$harness"; overlay=$(realpath "${GEMMA4_OVERLAY:?Set the Commit0-Lite controller overlay}") ;;
    *) exit 2 ;;
esac
if [[ ${GEMMA4_CHECK_ONLY:-0} == 1 ]]; then
    if [[ "$benchmark" == paperbench ]]; then
        PYTHONPATH="$harness/source:$overlay" "$python" "$code/test_harness.py" "$harness/source" "$inputs/plans" "$task"
    fi
    exit 0
fi
: "${SLURM_JOB_ID:?Run in a Slurm allocation with one MI355X and ten CPUs per rollout}"
: "${GEMMA4_AGENT_IMAGE:?Set the prepared task agent-server image}"
model=$(realpath "${GEMMA4_MODEL_DIR:?Set the Gemma snapshot directory}")
result=$(realpath -m "${GEMMA4_OUTPUT:?Set a fresh output root for this invocation}")
serving=$(realpath "${GEMMA4_SERVING:?Set the prepared vLLM root}")
ratio=$profile arm=shared
if [[ "$profile" == stock ]]; then ratio=r8; arm=stock; fi
export root="$serving/$ratio"
test "$(cat "$root/api/.source-sha256")" = 34dbd8d9632b85662947e02bde1914e7021b9382dfb117114f7fbaea90bc7fd1
test -s "$model/chat_template.jinja"
export GEMMA4_MODEL_DIR=$model
docker image inspect "$GEMMA4_AGENT_IMAGE" >/dev/null
dest="$result/$benchmark/$tag/$profile-$seed-$arm"
mkdir -p "$(dirname "$dest")"
mkdir "$dest"
ln -s "$harness/source" "$inputs/plans" "$dest/"
if [[ "$benchmark" == paperbench ]]; then
    ln -s "$inputs/data" "$dest/"
else
    ln -s "$harness/starters" "$dest/"
fi
printf '{"papers":["%s"],"request_seed":%s}\n' "$task" "$seed" >"$dest/experiment.json"
export PYTHONPATH="$overlay:$harness"
export STORM_PAPERBENCH_GPU_COUNT=${GEMMA4_GPU_COUNT:-1}
export STORM_PAPERBENCH_GPU_INDEX=${GEMMA4_GPU_INDEX:-0}
export STORM_PAPERBENCH_WORKER_WAIT_TIMEOUT=7200 STORM_PAPERBENCH_WORKER_STOP_TIMEOUT=120
export STORM_PAPERBENCH_LAYER_BENCHMARK=1
export STORM_PAPERBENCH_RUN_VARIANT="gemma4-$tag-$profile-$seed"
export STORM_PAPERBENCH_PORT_BASE=$((33000 + SLURM_JOB_ID % 2000 * 8))
"$python" -u "$code/pilot.py" "$dest" "$arm" --single-gpu --image "$GEMMA4_AGENT_IMAGE" >"$dest/start.log" 2>&1
if [[ "$benchmark" == paperbench ]]; then
    "$python" "$code/verify.py" "$dest"
else
    if [[ "$arm" == shared ]]; then grep -q G4_PUBLISH "$dest/runs/$arm/"server*.log; fi
    ( cd "$harness"; "$python" "$code/score.py" "$task" "$dest/runs/$arm/$task" )
fi
