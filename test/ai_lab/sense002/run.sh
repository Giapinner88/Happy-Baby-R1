#!/usr/bin/env bash
set -euo pipefail
a="$HOME/workspace/hb-assets"
b="$a/benchmarks/SENSE002"
py="$a/environments/sense002/bin/python"
cd "$(dirname "$0")"
out=$(mktemp -d "$b/run.XXXXXXXX")
echo "$out"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
gpu=${GPU:?select an idle GPU first}
export CUDA_VISIBLE_DEVICES="$gpu"
nvidia-smi -i "$gpu" --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits | awk -F, '$1>256 || $2>2 {exit 1}'
model="$a/models/qwen3-vl-4b-instruct/1cd86afb9a95c410a6038ab3b40d8b578c892266"
git rev-parse HEAD > "$out/sha"
sha256sum *.py run.sh "$b"/*.{jpg,png,onnx} > "$out/hashes"
"$a/environments/llama.cpp-b13559/build/bin/llama-server" --host 127.0.0.1 --port 19872 -np 1 -c 2048 -ngl 99 -cram 0 -m "$model/Qwen3VL-4B-Instruct-Q8_0.gguf" --mmproj "$model/mmproj-Qwen3VL-4B-Instruct-F16.gguf" >"$out/server.log" 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || true; wait "$server" || true' EXIT
for i in {1..90}; do
    kill -0 "$server"
    if curl -fs --noproxy '*' http://127.0.0.1:19872/health >/dev/null; then break; fi
    sleep 1
done
kill -0 "$server"
curl -fs --noproxy '*' http://127.0.0.1:19872/health
nvidia-smi -i "$gpu" --query-gpu=memory.used,utilization.gpu --format=csv -l 1 > "$out/gpu.csv" &
monitor=$!
trap 'kill "$monitor" "$server" 2>/dev/null || true; wait "$monitor" "$server" || true' EXIT
"$py" bench.py "$b" "$out" > "$out/bench.log" 2>&1
