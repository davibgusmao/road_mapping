"""
Utilitário leve e determinístico de vetorização esparsa (lexical PT-BR + códigos DNIT/CONTRAN/OCR).
Compartilhado entre o Estágio 6 (indexação Qdrant) e a API FastAPI (busca híbrida em <1 ms).
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter


STOPWORDS_PT = {
    "a", "o", "as", "os", "de", "da", "do", "das", "dos", "e", "em", "no", "na", "nos", "nas",
    "um", "uma", "uns", "umas", "com", "sem", "por", "para", "que", "se", "ao", "aos", "ou",
    "esta", "este", "esse", "essa", "foi", "sao", "ser", "ha", "mais", "como", "pelo", "pela",
}

SPARSE_DIM = 65536


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def tokenize_lexical(text: str) -> list[str]:
    if not text:
        return []
    clean = _strip_accents(text.lower())
    # Preserva códigos com hífen/barra (ex: r-19, br-020, km/h) e palavras/números
    raw_tokens = re.findall(r"[a-z0-9]+(?:[-/][a-z0-9]+)*", clean)
    tokens: list[str] = []
    for tok in raw_tokens:
        if len(tok) < 2 or tok in STOPWORDS_PT:
            continue
        tokens.append(tok)
        # Se for código composto (ex: r-19 ou 80km/h), indexa partes também
        if "-" in tok or "/" in tok:
            for part in re.split(r"[-/]", tok):
                if len(part) >= 2 and part not in STOPWORDS_PT:
                    tokens.append(part)
    # Bigramas leves para expressões rodoviárias ("80 km/h", "couro jacare", "meio fio")
    bigrams = [f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1)]
    return tokens + bigrams


def text_to_sparse_vector(text: str) -> tuple[list[int], list[float]]:
    """Retorna (indices, values) ordenados e normalizados L2 para Qdrant SparseVector."""
    tokens = tokenize_lexical(text)
    if not tokens:
        return [], []
    counts = Counter(tokens)
    bucket: dict[int, float] = {}
    for tok, cnt in counts.items():
        h = hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest()
        idx = int.from_bytes(h, "little") % SPARSE_DIM
        # Ponderação sublinear TF (1 + log(tf)), com boost leve para códigos/números
        w = 1.0 + math.log(cnt)
        if any(c.isdigit() for c in tok):
            w *= 1.35
        bucket[idx] = bucket.get(idx, 0.0) + w

    norm = math.sqrt(sum(v * v for v in bucket.values())) or 1.0
    items = sorted(bucket.items())
    return [k for k, _ in items], [round(v / norm, 5) for _, v in items]
