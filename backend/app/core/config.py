from pathlib import Path
import os


PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = Path(os.getenv("DATA_DIR", str(PROJECT_ROOT / "data")))

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://roadmap:roadmap_dev@localhost:5432/road_mapping",
)
QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
VISUAL_MODEL_ID = os.getenv("VISUAL_MODEL_ID", "google/siglip2-base-patch16-384")
TEXT_MODEL_ID = os.getenv("TEXT_MODEL_ID", "BAAI/bge-m3")
EMBEDDING_DEVICE = os.getenv("EMBEDDING_DEVICE", "cpu")  # CPU deixa 100% da GPU livre para jobs batch


def _extract_rel_under_data(raw_path: str | None) -> str | None:
    if not raw_path:
        return None
    try:
        rel = Path(raw_path).resolve().relative_to(DATA_DIR.resolve())
        return rel.as_posix()
    except ValueError:
        pass
    normalized = raw_path.replace("\\", "/")
    marker = "/data/"
    idx = normalized.lower().rfind(marker)
    if idx != -1:
        return normalized[idx + len(marker) :].lstrip("/")
    return None


def resolve_data_path(raw_path: str | None) -> Path | None:
    if not raw_path:
        return None
    direct = Path(raw_path)
    if direct.exists():
        return direct
    rel = _extract_rel_under_data(raw_path)
    if rel:
        candidate = DATA_DIR / rel
        if candidate.exists():
            return candidate
    return None


def to_media_url(abs_path: str | None) -> str | None:
    rel = _extract_rel_under_data(abs_path)
    if not rel:
        return None
    return f"/media/{rel}"
