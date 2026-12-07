"""
Serviço lazy-loaded de embeddings para busca em tempo real (FastAPI):
  - BGE-M3 (denso PT-BR 1024d)
  - SigLIP 2 (visual 768d para upload de imagem de referência e cross-modal texto->imagem)
  - Vetor esparso lexical PT-BR/OCR (<1 ms)

Roda em CPU por padrão (61 GB RAM no servidor) para não competir com a VRAM da RTX 4070 Ti SUPER.
"""

from __future__ import annotations

import io
import threading
from typing import Any

import torch
from PIL import Image
from transformers import AutoModel, AutoProcessor, AutoTokenizer

from backend.app.core.config import EMBEDDING_DEVICE, TEXT_MODEL_ID, VISUAL_MODEL_ID
from pipeline.stages.sparse_utils import text_to_sparse_vector


class EmbeddingService:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._text_tok: Any = None
        self._text_model: Any = None
        self._vis_proc: Any = None
        self._vis_model: Any = None

    def _ensure_text_model(self) -> None:
        if self._text_model is not None:
            return
        with self._lock:
            if self._text_model is None:
                self._text_tok = AutoTokenizer.from_pretrained(TEXT_MODEL_ID)
                self._text_model = AutoModel.from_pretrained(TEXT_MODEL_ID).to(EMBEDDING_DEVICE)
                self._text_model.eval()

    def _ensure_visual_model(self) -> None:
        if self._vis_model is not None:
            return
        with self._lock:
            if self._vis_model is None:
                self._vis_proc = AutoProcessor.from_pretrained(VISUAL_MODEL_ID)
                self._vis_model = AutoModel.from_pretrained(VISUAL_MODEL_ID).to(EMBEDDING_DEVICE)
                self._vis_model.eval()

    @torch.no_grad()
    def encode_text_dense(self, text: str) -> list[float]:
        self._ensure_text_model()
        enc = self._text_tok([text], padding=True, truncation=True, max_length=256, return_tensors="pt").to(
            EMBEDDING_DEVICE
        )
        out = self._text_model(**enc)
        vec = torch.nn.functional.normalize(out.last_hidden_state[:, 0], p=2, dim=-1)[0]
        return vec.cpu().float().tolist()

    def encode_text_sparse(self, text: str) -> tuple[list[int], list[float]]:
        return text_to_sparse_vector(text)

    @torch.no_grad()
    def encode_image_bytes(self, image_bytes: bytes) -> list[float]:
        self._ensure_visual_model()
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        inputs = self._vis_proc(images=[img], return_tensors="pt").to(EMBEDDING_DEVICE)
        feats = self._vis_model.get_image_features(**inputs)
        if not isinstance(feats, torch.Tensor):
            feats = feats.pooler_output
        vec = torch.nn.functional.normalize(feats, p=2, dim=-1)[0]
        return vec.cpu().float().tolist()


embedding_service = EmbeddingService()
