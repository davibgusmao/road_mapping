"""
Backend API (FastAPI) — Sistema de Análise Rodoviária Brasileira (DNIT / TCU).
Roda no Servidor Linux (192.168.31.98:8000) com CORS liberado para o Frontend no Mac Mini M4.
"""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from qdrant_client import QdrantClient

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.core.config import DATA_DIR, QDRANT_URL
from backend.app.core.db import get_conn
from backend.app.routers import frames, inspections, map as map_router, reports, search

app = FastAPI(
    title="Road Mapping Brasil — API DNIT / TCU",
    description="API geoespacial, busca híbrida/visual (Qdrant) e relatórios auditáveis DNIT/TCU.",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve mídia (originais 360°, 4 vistas retilíneas, crops, imagens anotadas e relatórios)
DATA_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=str(DATA_DIR)), name="media")

app.include_router(inspections.router)
app.include_router(map_router.router)
app.include_router(frames.router)
app.include_router(search.router)
app.include_router(reports.router)


@app.get("/health")
def health():
    pg_ok = False
    qd_ok = False
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                pg_ok = True
    except Exception:
        pg_ok = False

    try:
        cols = QdrantClient(url=QDRANT_URL).get_collections()
        qd_ok = cols is not None
    except Exception:
        qd_ok = False

    return {"status": "ok" if (pg_ok and qd_ok) else "degraded", "postgis": pg_ok, "qdrant": qd_ok}
