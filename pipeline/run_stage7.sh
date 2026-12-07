#!/usr/bin/env bash
set -euo pipefail

INSPECTION_NAME="${1:-trecho_360_080}"
LLM_MODEL="${LLM_MODEL:-Qwen/Qwen3-VL-8B-Instruct-FP8}"

cd ~/Road_mapping

stop_vllm() {
  if [ -f /tmp/vllm_stage7.pid ]; then
    local pid
    pid=$(cat /tmp/vllm_stage7.pid)
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 1
      done
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f /tmp/vllm_stage7.pid
  fi
}
trap stop_vllm EXIT

echo "================ Subindo vLLM ($LLM_MODEL) para Relatório DNIT/TCU ================"
stop_vllm
sleep 1
.venv-vlm/bin/vllm serve "$LLM_MODEL" \
  --host 127.0.0.1 --port 8001 \
  --max-model-len 8192 \
  --max-num-seqs 1 \
  --enforce-eager \
  --gpu-memory-utilization 0.88 \
  --limit-mm-per-prompt '{"image": 0}' > /tmp/vllm_stage7.log 2>&1 &
PID=$!
echo "$PID" > /tmp/vllm_stage7.pid

READY=0
for _ in $(seq 1 180); do
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "[ERROR] vLLM encerrou antes de ficar pronto:"
    tail -n 25 /tmp/vllm_stage7.log
    exit 1
  fi
  if curl -sf http://127.0.0.1:8001/health >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 2
done
if [ "$READY" -ne 1 ]; then
  echo "[ERROR] Timeout aguardando vLLM"
  exit 1
fi

.venv-cv/bin/python pipeline/stages/s7_report.py \
  --name "$INSPECTION_NAME" \
  --llm-url http://127.0.0.1:8001 \
  --model "$LLM_MODEL"

stop_vllm
echo "STAGE7_REPORT_DONE"
