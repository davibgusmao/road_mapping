#!/usr/bin/env bash
set -euo pipefail

cd ~/Road_mapping
mkdir -p data/processed/trecho_360_080/benchmarks
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

stop_vllm() {
  if [ -f /tmp/vllm_bench.pid ]; then
    local pid
    pid=$(cat /tmp/vllm_bench.pid)
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 1
      done
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f /tmp/vllm_bench.pid
  fi
}

trap stop_vllm EXIT

run_one_model() {
  local MODEL="$1"
  local OUT_JSON="$2"
  shift 2
  local LOG="/tmp/vllm_$(echo "$MODEL" | tr '/:' '__').log"

  echo "============================================================"
  echo "Starting vLLM for: $MODEL"
  echo "============================================================"
  stop_vllm
  sleep 2

  .venv-vlm/bin/vllm serve "$MODEL" \
    --host 127.0.0.1 --port 8001 \
    --max-model-len 4096 \
    --max-num-seqs 2 \
    --enforce-eager \
    --limit-mm-per-prompt '{"image": 2}' \
    "$@" > "$LOG" 2>&1 &
  local PID=$!
  echo "$PID" > /tmp/vllm_bench.pid

  local READY=0
  for _ in $(seq 1 240); do
    if ! kill -0 "$PID" 2>/dev/null; then
      echo "[ERROR] vLLM exited early for $MODEL. Root cause:"
      grep -E "Error:|OutOfMemory|ValueError|RuntimeError" "$LOG" | tail -n 10 || tail -n 20 "$LOG"
      rm -f /tmp/vllm_bench.pid
      return 1
    fi
    if curl -sf http://127.0.0.1:8001/health >/dev/null 2>&1; then
      READY=1
      break
    fi
    sleep 3
  done

  if [ "$READY" -ne 1 ]; then
    echo "[ERROR] Timed out waiting for $MODEL."
    tail -n 20 "$LOG"
    stop_vllm
    return 1
  fi

  echo "[OK] $MODEL ready! Running benchmark on 5 frames (front + right)..."
  .venv-vlm/bin/python pipeline/benchmarks/benchmark_vlm.py \
    --manifest data/processed/trecho_360_080/stage1_manifest.json \
    --base-url http://127.0.0.1:8001 \
    --model "$MODEL" \
    --indices "0,9,10,19,34" \
    --views "front,right" \
    --output "$OUT_JSON"

  stop_vllm
  sleep 3
  return 0
}

# 1) NVIDIA Nemotron Nano 12B v2 VL FP8 (já em cache! Testando com --enforce-eager para caber em 16 GB)
run_one_model "nvidia/NVIDIA-Nemotron-Nano-12B-v2-VL-FP8" \
  "data/processed/trecho_360_080/benchmarks/nvidia_nemotron_12b_vl_fp8.json" \
  --trust-remote-code --gpu-memory-utilization 0.94 || echo "[SKIP] Nemotron 12B FP8 não coube em 16 GB."

# 2) NVIDIA Cosmos-Reason1-7B em FP8 dinâmico (~8 GB VRAM, focado em Physical AI / direção)
run_one_model "nvidia/Cosmos-Reason1-7B" \
  "data/processed/trecho_360_080/benchmarks/nvidia_cosmos_reason1_7b_fp8.json" \
  --quantization fp8 --gpu-memory-utilization 0.90 || echo "[SKIP] Cosmos-Reason1-7B falhou."

# 3) Qwen3-VL-8B-Instruct-FP8 (~9 GB VRAM, última geração em grounding, OCR e PT-BR)
run_one_model "Qwen/Qwen3-VL-8B-Instruct-FP8" \
  "data/processed/trecho_360_080/benchmarks/qwen3_vl_8b_fp8.json" \
  --gpu-memory-utilization 0.90 || echo "[SKIP] Qwen3-VL-8B-FP8 falhou."

echo "BENCHMARK_V2_DONE"
ls -lh data/processed/trecho_360_080/benchmarks/
