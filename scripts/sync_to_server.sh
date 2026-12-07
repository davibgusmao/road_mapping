#!/usr/bin/env bash
set -euo pipefail

REMOTE_HOST="${REMOTE_HOST:-davi@192.168.31.98}"
REMOTE_DIR="${REMOTE_DIR:-~/Road_mapping}"
LOCAL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "Sincronizando código: ${LOCAL_DIR} -> ${REMOTE_HOST}:${REMOTE_DIR}"
rsync -avz --delete \
  --exclude '.git/' \
  --exclude '.DS_Store' \
  --exclude '.venv*/' \
  --exclude 'venv*/' \
  --exclude '__pycache__/' \
  --exclude 'node_modules/' \
  --exclude 'frontend/dist/' \
  --exclude 'frontend/.next/' \
  --exclude 'data/' \
  --exclude '360_080/' \
  "${LOCAL_DIR}/" "${REMOTE_HOST}:${REMOTE_DIR}/"

if [[ "${1:-}" == "--with-sample-data" ]]; then
  echo "Sincronizando amostra 360_080 -> ${REMOTE_HOST}:${REMOTE_DIR}/data/raw/360_080/"
  ssh "${REMOTE_HOST}" "mkdir -p ${REMOTE_DIR}/data/raw/360_080"
  rsync -avz --progress "${LOCAL_DIR}/360_080/" "${REMOTE_HOST}:${REMOTE_DIR}/data/raw/360_080/"
fi

echo "Sincronização concluída."
