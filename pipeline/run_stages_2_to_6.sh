#!/usr/bin/env bash
set -euo pipefail

INSPECTION_NAME="${1:-trecho_360_080}"
VLM_MODEL="${VLM_MODEL:-Qwen/Qwen3-VL-8B-Instruct-FP8}"

cd ~/Road_mapping
BASE_DIR="data/processed/${INSPECTION_NAME}"
MANIFEST="${BASE_DIR}/stage1_manifest.json"

if [ ! -f "$MANIFEST" ]; then
  echo "[ERROR] Manifesto do Estágio 1 não encontrado: $MANIFEST"
  exit 1
fi

stop_vllm() {
  if [ -f /tmp/vllm_stage5.pid ]; then
    local pid
    pid=$(cat /tmp/vllm_stage5.pid)
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 1
      done
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f /tmp/vllm_stage5.pid
  fi
}
trap stop_vllm EXIT

echo "================ ESTÁGIO 2: Detecção (Grounding DINO) + SAM ================"
.venv-cv/bin/python pipeline/stages/s2_detect_seg.py --manifest "$MANIFEST"

echo "================ ESTÁGIO 3: Depth Anything V2 Metric + Projeção GPS 3D ================"
.venv-cv/bin/python pipeline/stages/s3_depth_geo.py \
  --manifest "$MANIFEST" \
  --stage2 "${BASE_DIR}/stage2_detections.json" \
  --save-depth-vis

echo "================ ESTÁGIO 4: Deduplicação Geoespacial + Best-Shot ================"
.venv-cv/bin/python pipeline/stages/s4_dedup.py \
  --manifest "$MANIFEST" \
  --stage3 "${BASE_DIR}/stage3_geometry.json"

echo "================ ESTÁGIO 5: Subindo vLLM ($VLM_MODEL) + RapidOCR ================"
stop_vllm
sleep 2
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
.venv-vlm/bin/vllm serve "$VLM_MODEL" \
  --host 127.0.0.1 --port 8001 \
  --max-model-len 6144 \
  --max-num-seqs 4 \
  --gpu-memory-utilization 0.90 \
  --limit-mm-per-prompt '{"image": 2}' > /tmp/vllm_stage5.log 2>&1 &
PID=$!
echo "$PID" > /tmp/vllm_stage5.pid

READY=0
for _ in $(seq 1 180); do
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "[ERROR] vLLM encerrou antes de ficar pronto:"
    tail -n 30 /tmp/vllm_stage5.log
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
  tail -n 25 /tmp/vllm_stage5.log
  exit 1
fi

.venv-cv/bin/python pipeline/stages/s5_vlm_ocr.py \
  --manifest "$MANIFEST" \
  --stage4 "${BASE_DIR}/stage4_candidates.json" \
  --base-url http://127.0.0.1:8001 \
  --model "$VLM_MODEL" \
  --concurrency 3

echo "================ Desligando vLLM para liberar 100% VRAM ================"
stop_vllm
sleep 3

echo "================ ESTÁGIO 6: PostGIS + Qdrant (SigLIP 2 + BGE-M3) ================"
.venv-cv/bin/python pipeline/stages/s6_index.py \
  --manifest "$MANIFEST" \
  --stage5 "${BASE_DIR}/stage5_vlm_ocr.json"

echo "================ VERIFICAÇÃO FINAL POSTGIS & QDRANT ================"
docker exec road_mapping_postgis psql -U roadmap -d road_mapping -c "
  SELECT name, status, frame_count, total_length_m, weather_summary FROM inspections;
  SELECT category_group, category_dnit, severity, count(*), round(avg(est_area_m2)::numeric, 3) AS avg_area_m2
    FROM occurrences GROUP BY 1,2,3 ORDER BY 1,4 DESC;
  SELECT scale_m, count(*) AS segments, round(avg(condition_index)::numeric, 1) AS avg_idx
    FROM road_segments GROUP BY 1 ORDER BY 1;
"
curl -s http://localhost:6333/collections/frames | python3 -c "import sys,json; d=json.load(sys.stdin)['result']; print('Qdrant frames points:', d['points_count'], 'status:', d['status'])"
curl -s http://localhost:6333/collections/occurrences | python3 -c "import sys,json; d=json.load(sys.stdin)['result']; print('Qdrant occurrences points:', d['points_count'], 'status:', d['status'])"
echo "PIPELINE_STAGES_2_TO_6_DONE"
