set -euo pipefail
umask 022
cd /src
if [[ "$BANK" == prep ]];then
 d=$(python3 -c 'import importlib.util; print(next(iter(importlib.util.find_spec("vllm").submodule_search_locations)))' |tail -1)
 d=/usr/local/lib/python3.12/dist-packages/vllm
 test -d "$d" || d=$(find /usr/local /opt -type d -path '*/site-packages/vllm' -print -quit)
 for f in $(cd "$d" && find . -name '*.so' -o -name '_version.py');do
  mkdir -p vllm/$(dirname "$f")
  ln -sf "$d/$f" vllm/"$f"
 done
 python -c 'import vllm,vllm._C;from agentic_kv.connector import Gemma4AgenticKVConnector;from vllm.model_executor.models.gemma4 import Gemma4Attention;print(vllm.__version__)'
 exit
fi
export GEMMA4_TOKENIZER=/model GEMMA4_MODEL=/model VLLM_ROOT=/src
export VLLM_LOGGING_LEVEL=INFO
if [[ "$PHASE" == kl ]];then
 export VLLM_ENABLE_V1_MULTIPROCESSING=0
 python -u kl.py
 exit
fi
python examples/features/gemma4_shared_kv/serve.py > /out/server.log 2>&1 &
server=$!
trap 'kill -TERM "$server" 2>/dev/null || true; wait "$server" || true' EXIT
for i in $(seq 1 600);do
 kill -0 "$server" || exit 1
 if curl -fs http://127.0.0.1:8103/health >/dev/null;then break;fi
 sleep 1
done
python -u continuous.py
