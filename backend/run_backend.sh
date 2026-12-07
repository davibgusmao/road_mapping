#!/usr/bin/env bash
set -euo pipefail

cd ~/Road_mapping
if [ -f /tmp/road_mapping_api.pid ]; then
  OLD_PID=$(cat /tmp/road_mapping_api.pid)
  if kill -0 "$OLD_PID" 2>/dev/null; then
    kill "$OLD_PID" 2>/dev/null || true
    sleep 1
  fi
fi

nohup .venv-cv/bin/uvicorn backend.app.main:app \
  --host 0.0.0.0 \
  --port 8000 \
  --workers 1 > /tmp/road_mapping_api.log 2>&1 < /dev/null &
echo $! > /tmp/road_mapping_api.pid

for _ in $(seq 1 20); do
  if curl -sf http://127.0.0.1:8000/health >/dev/null 2>&1; then
    echo "FASTAPI_UP: $(curl -s http://127.0.0.1:8000/health)"
    exit 0
  fi
  sleep 1
done

echo "[ERROR] FastAPI failed to start:"
tail -n 30 /tmp/road_mapping_api.log
exit 1
