#!/usr/bin/env bash
# Our own llama-server on one idle card, the route benchmark, and the server is gone again.
#   GPU=0 route_run.sh CASES_DIR [ROUNDS]
set -euo pipefail
a="$HOME/workspace/hb-assets"
cases=$(realpath "$1"); rounds=${2:-3}
here=$(cd "$(dirname "$0")" && pwd)
gpu=${GPU:?select an idle GPU first}
nvidia-smi -i "$gpu" --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits | awk -F, '$1>400 || $2>5 {print "card is busy"; exit 1}'
mkdir -p "$a/benchmarks/KB002/route"
out=$(mktemp -d "$a/benchmarks/KB002/route/run.XXXXXXXX")
echo "$out"
model="$a/models/qwen3-vl-4b-instruct/1cd86afb9a95c410a6038ab3b40d8b578c892266"
{ git -C "$here" rev-parse HEAD; git -C "$here" status --porcelain; sha256sum "$here"/*.py "$cases"/*.json; } > "$out/made_with"
CUDA_VISIBLE_DEVICES="$gpu" "$a/environments/llama.cpp-b13559/build/bin/llama-server" --host 127.0.0.1 --port 19874 -np 1 -c 4096 -ngl 99 -cram 0 \
    -m "$model/${HB_QWEN_MODEL:-Qwen3VL-4B-Instruct-Q4_K_M.gguf}" >"$out/server.log" 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || true; wait "$server" || true' EXIT
for _ in {1..90}; do
    kill -0 "$server"
    curl -fs --noproxy '*' http://127.0.0.1:19874/health >/dev/null && break
    sleep 1
done
export PYTHONDONTWRITEBYTECODE=1
py="$a/environments/voice/bin/python"
"$py" "$here/route_bench.py" run --cases "$cases" --out "$out" --library "$here/knowledge/samples" --rounds "$rounds"
nvidia-smi -i "$gpu" --query-gpu=memory.used --format=csv,noheader > "$out/gpu_memory"
"$py" "$here/route_bench.py" report --cases "$cases" --out "$out" --library "$here/knowledge/samples" | tee "$out/table.txt"
