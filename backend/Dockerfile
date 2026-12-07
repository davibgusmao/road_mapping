FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/root/.cache/huggingface \
    EMBEDDING_DEVICE=cpu

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Instala PyTorch CPU-only (imagem muito menor e suficiente para busca/embeddings em produção)
RUN pip install --no-cache-dir \
    --index-url https://download.pytorch.org/whl/cpu \
    torch

COPY backend/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Copia API e utilitário compartilhado de vetorização esparsa
COPY backend ./backend
COPY pipeline/__init__.py ./pipeline/__init__.py
COPY pipeline/config.py ./pipeline/config.py
COPY pipeline/stages/__init__.py ./pipeline/stages/__init__.py
COPY pipeline/stages/sparse_utils.py ./pipeline/stages/sparse_utils.py

RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

