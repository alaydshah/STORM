#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 3 ]] || { echo "Usage: $0 OWN166_SOURCE_TGZ SERVING_DIR {r6|r8|r10}" >&2; exit 2; }
archive=$(realpath "$1")
out=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$2")
ratio=$3
case "$ratio" in r6|r8|r10) ;; *) exit 2 ;; esac
code=$(cd "$(dirname "$0")" && pwd)
sha=34dbd8d9632b85662947e02bde1914e7021b9382dfb117114f7fbaea90bc7fd1
[[ $(sha256sum "$archive" | cut -d' ' -f1) == "$sha" ]]
mkdir -p "$out/$ratio"
tmp=$(mktemp -d "$out/$ratio/stage.XXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
tar -xzf "$archive" -C "$tmp"
(
    cd "$tmp"
    cp -r examples/features/gemma4_shared_kv/{agentic_kv,serve.py} .
    python3 "$code/patch.py"
    python3 "$code/prepare_source.py" "${ratio#r}"
    grep -q "initial = 32, append_limit = 24, target = ${ratio#r};" agentic_kv/resident.cu
)
if [[ ${GEMMA4_CHECK_ONLY:-0} == 1 ]]; then
    printf 'Prepared Gemma 4 %s source (CPU check)\n' "$ratio"
    exit 0
fi
docker run --rm --network none -v "$tmp:/src" -v "$code/inside147.sh:/inside147.sh:ro" \
    -w /src -e BANK=prep -e PYTHONPATH=/src --entrypoint bash \
    vllm/vllm-openai-rocm:v0.30.0 /inside147.sh
printf '%s\n' "$sha" >"$tmp/.source-sha256"
mv -T "$tmp" "$out/$ratio/api"
