#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 3 ]] || { echo "Usage: $0 {paperbench|commit0-lite} TASK OUTPUT_IMAGE" >&2; exit 2; }
benchmark=$1 task=$2 image=$3
base=${GEMMA4_BASE_AGENT_IMAGE:?Set the archived pb171 agent-server base image}
harness=$(realpath "${GEMMA4_HARNESS:?Set the staged harness root}")
code=$(cd "$(dirname "$0")" && pwd)
tag=$(python3 "$code/verify_inputs.py" "$benchmark" "$task" "$harness")
user=$(docker inspect --format '{{.Config.User}}' "$base")
build=$(mktemp -d)
trap 'rm -rf -- "$build"' EXIT
cp "$harness/source/core/execution.py" "$build/"
cp "$harness/"{pb179_guard.py,sdk179.py,stage179.py} "$build/"
cp "$code/harness/sdk_patch.py" "$build/"
if [[ "$benchmark" == commit0-lite ]]; then
    cp "$harness/plans/"*.json "$build/"
    cat >"$build/Dockerfile" <<EOF
FROM python:3.10-slim-bookworm AS py
RUN pip install --no-cache-dir "pytest==7.4.4" pytest-json-report pytest-cov==4.1.0 pytest-timeout==2.4.0 "wrapt<2" "redis<6" typing_extensions packaging six
FROM $base
USER root
COPY --from=py /usr/local/ /opt/taskpy/
ENV PATH="/opt/taskpy/bin:\$PATH" LD_LIBRARY_PATH="/opt/taskpy/lib"
COPY --chmod=644 *.json /agent-server/.venv/lib/python3.13/site-packages/
EOF
else
    cp "$harness/paper184.py" "$build/"
    cp "$harness/$tag/"{submission.json,paper_probe.py,owner,smoke} "$build/"
    cat >"$build/Dockerfile" <<EOF
FROM $base
USER root
COPY --chmod=644 paper184.py submission.json paper_probe.py /agent-server/.venv/lib/python3.13/site-packages/
COPY --chmod=644 paper184.py submission.json paper_probe.py owner smoke /opt/
EOF
fi
cat >>"$build/Dockerfile" <<EOF
COPY --chmod=644 execution.py /agent-server/.venv/lib/python3.13/site-packages/pb174_state.py
COPY --chmod=644 pb179_guard.py /agent-server/.venv/lib/python3.13/site-packages/
COPY --chmod=644 sdk_patch.py sdk179.py stage179.py /opt/
RUN /agent-server/.venv/bin/python /opt/sdk179.py /agent-server/.venv/lib/python3.13/site-packages && /agent-server/.venv/bin/python /opt/sdk_patch.py /agent-server/.venv/lib/python3.13/site-packages
USER ${user:-root}
EOF
docker build -t "$image" "$build"
