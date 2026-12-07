from typing import Literal
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from qdrant_client import QdrantClient, models

from backend.app.core.config import QDRANT_URL, to_media_url
from backend.app.core.db import get_conn
from backend.app.services.embeddings import embedding_service

router = APIRouter(prefix="/api/search", tags=["search"])


def _qdrant() -> QdrantClient:
    return QdrantClient(url=QDRANT_URL)


def _build_filter(
    inspection_id: str | None = None,
    category_group: str | None = None,
    category_dnit: str | None = None,
    severity: str | None = None,
    min_area_m2: float | None = None,
    km_min: float | None = None,
    km_max: float | None = None,
    lat: float | None = None,
    lon: float | None = None,
    radius_m: float | None = None,
) -> models.Filter | None:
    must: list[models.Condition] = []
    if inspection_id:
        must.append(models.FieldCondition(key="inspection_id", match=models.MatchValue(value=inspection_id)))
    if category_group:
        must.append(models.FieldCondition(key="category_group", match=models.MatchValue(value=category_group)))
    if category_dnit:
        must.append(models.FieldCondition(key="category_dnit", match=models.MatchValue(value=category_dnit)))
    if severity:
        must.append(models.FieldCondition(key="severity", match=models.MatchValue(value=severity)))
    if min_area_m2 is not None:
        must.append(models.FieldCondition(key="est_area_m2", range=models.Range(gte=min_area_m2)))
    if km_min is not None or km_max is not None:
        must.append(
            models.FieldCondition(
                key="km_offset_m",
                range=models.Range(
                    gte=km_min * 1000.0 if km_min is not None else None,
                    lte=km_max * 1000.0 if km_max is not None else None,
                ),
            )
        )
    if lat is not None and lon is not None and radius_m is not None:
        must.append(
            models.FieldCondition(
                key="location",
                geo_radius=models.GeoRadius(
                    center=models.GeoPoint(lat=lat, lon=lon),
                    radius=radius_m,
                ),
            )
        )
    return models.Filter(must=must) if must else None


def _attach_media_urls(collection: str, hits: list[dict]) -> list[dict]:
    if not hits:
        return []
    ids = [h["id"] for h in hits]
    media_map: dict[str, dict] = {}
    with get_conn() as conn:
        with conn.cursor() as cur:
            if collection == "occurrences":
                cur.execute(
                    """
                    SELECT id::text AS id, crop_path, annotated_path
                    FROM occurrences WHERE id::text = ANY(%s)
                    """,
                    (ids,),
                )
                for r in cur.fetchall():
                    media_map[r["id"]] = {
                        "crop_url": to_media_url(r["crop_path"]),
                        "annotated_url": to_media_url(r["annotated_path"]),
                    }
            else:
                cur.execute(
                    """
                    SELECT f.id::text AS id, fv.image_path AS front_path
                    FROM frames f
                    LEFT JOIN frame_views fv ON fv.frame_id = f.id AND fv.view_type = 'front'
                    WHERE f.id::text = ANY(%s)
                    """,
                    (ids,),
                )
                for r in cur.fetchall():
                    media_map[r["id"]] = {"front_url": to_media_url(r["front_path"])}
    for h in hits:
        h.update(media_map.get(h["id"], {}))
    return hits


class TextSearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    collection: Literal["occurrences", "frames"] = "occurrences"
    limit: int = Field(12, ge=1, le=50)
    inspection_id: str | None = None
    category_group: str | None = None
    category_dnit: str | None = None
    severity: str | None = None
    min_area_m2: float | None = None
    km_min: float | None = None
    km_max: float | None = None
    lat: float | None = None
    lon: float | None = None
    radius_m: float | None = None


@router.post("/text")
def search_text_hybrid(req: TextSearchRequest):
    """Busca textual híbrida (BGE-M3 denso PT-BR + esparso lexical/OCR com fusão RRF + filtros geo)."""
    dense_vec = embedding_service.encode_text_dense(req.query)
    sp_idx, sp_val = embedding_service.encode_text_sparse(req.query)
    qfilter = _build_filter(
        inspection_id=req.inspection_id,
        category_group=req.category_group if req.collection == "occurrences" else None,
        category_dnit=req.category_dnit if req.collection == "occurrences" else None,
        severity=req.severity if req.collection == "occurrences" else None,
        min_area_m2=req.min_area_m2 if req.collection == "occurrences" else None,
        km_min=req.km_min,
        km_max=req.km_max,
        lat=req.lat,
        lon=req.lon,
        radius_m=req.radius_m,
    )

    prefetch = [
        models.Prefetch(query=dense_vec, using="text_dense", filter=qfilter, limit=max(20, req.limit * 2))
    ]
    if sp_idx:
        prefetch.append(
            models.Prefetch(
                query=models.SparseVector(indices=sp_idx, values=sp_val),
                using="text_sparse",
                filter=qfilter,
                limit=max(20, req.limit * 2),
            )
        )

    res = _qdrant().query_points(
        collection_name=req.collection,
        prefetch=prefetch,
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        limit=req.limit,
    )
    hits = [{"id": str(p.id), "score": round(float(p.score), 4), **(p.payload or {})} for p in res.points]
    return {"collection": req.collection, "query": req.query, "items": _attach_media_urls(req.collection, hits)}


class SimilarByIdRequest(BaseModel):
    point_id: str
    collection: Literal["occurrences", "frames"] = "occurrences"
    limit: int = Field(10, ge=1, le=50)
    inspection_id: str | None = None
    category_group: str | None = None


@router.post("/similar")
def search_similar_by_id(req: SimilarByIdRequest):
    """Busca por semelhança visual (SigLIP 2) a partir de uma ocorrência ou frame existente."""
    client = _qdrant()
    pts = client.retrieve(collection_name=req.collection, ids=[req.point_id], with_vectors=True)
    if not pts:
        raise HTTPException(status_code=404, detail="Registro não encontrado no Qdrant")
    vec = pts[0].vector["visual"]
    qfilter = _build_filter(
        inspection_id=req.inspection_id,
        category_group=req.category_group if req.collection == "occurrences" else None,
    )
    res = client.query_points(
        collection_name=req.collection,
        query=vec,
        using="visual",
        query_filter=qfilter,
        limit=req.limit,
    )
    hits = [{"id": str(p.id), "score": round(float(p.score), 4), **(p.payload or {})} for p in res.points]
    return {"collection": req.collection, "source_id": req.point_id, "items": _attach_media_urls(req.collection, hits)}


@router.post("/similar/upload")
async def search_similar_by_upload(
    file: UploadFile = File(...),
    collection: Literal["occurrences", "frames"] = Form("occurrences"),
    limit: int = Form(10),
    inspection_id: str | None = Form(None),
    category_group: str | None = Form(None),
):
    """Busca por semelhança visual (SigLIP 2) a partir de uma imagem enviada pelo usuário."""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Arquivo de imagem vazio")
    vec = embedding_service.encode_image_bytes(raw)
    qfilter = _build_filter(
        inspection_id=inspection_id,
        category_group=category_group if collection == "occurrences" else None,
    )
    res = _qdrant().query_points(
        collection_name=collection,
        query=vec,
        using="visual",
        query_filter=qfilter,
        limit=limit,
    )
    hits = [{"id": str(p.id), "score": round(float(p.score), 4), **(p.payload or {})} for p in res.points]
    return {"collection": collection, "filename": file.filename, "items": _attach_media_urls(collection, hits)}
