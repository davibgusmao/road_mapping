import json
from pathlib import Path
from fastapi import APIRouter, Query
from backend.app.core.config import to_media_url
from backend.app.core.db import get_conn

router = APIRouter(prefix="/api/inspections/{inspection_id}/map", tags=["map"])


@router.get("/segments")
def get_map_segments(inspection_id: str, scale: int = Query(100, ge=100, le=1000)):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, scale_m, segment_index, start_m, end_m,
                       ST_AsGeoJSON(geom) AS geom_json,
                       metrics, condition_index, condition_label, critical_flags
                FROM road_segments
                WHERE inspection_id = %s AND scale_m = %s
                ORDER BY segment_index
                """,
                (inspection_id, scale),
            )
            rows = cur.fetchall()

    features = [
        {
            "type": "Feature",
            "id": r["id"],
            "geometry": json.loads(r["geom_json"]),
            "properties": {
                "id": r["id"],
                "scale_m": r["scale_m"],
                "segment_index": r["segment_index"],
                "start_m": r["start_m"],
                "end_m": r["end_m"],
                "metrics": r["metrics"],
                "condition_index": r["condition_index"],
                "condition_label": r["condition_label"],
                "critical_flags": r["critical_flags"],
            },
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "features": features}


@router.get("/occurrences")
def get_map_occurrences(
    inspection_id: str,
    category_group: str | None = None,
    category_dnit: str | None = None,
    severity: str | None = None,
    km_min: float | None = None,
    km_max: float | None = None,
):
    clauses = ["o.inspection_id = %s"]
    params: list = [inspection_id]
    if category_group:
        clauses.append("o.category_group = %s")
        params.append(category_group)
    if category_dnit:
        clauses.append("o.category_dnit = %s")
        params.append(category_dnit)
    if severity:
        clauses.append("o.severity = %s")
        params.append(severity)
    if km_min is not None:
        clauses.append("o.km_offset_m >= %s")
        params.append(km_min * 1000.0)
    if km_max is not None:
        clauses.append("o.km_offset_m <= %s")
        params.append(km_max * 1000.0)

    sql = f"""
        SELECT o.id::text AS id,
               o.best_frame_id::text AS best_frame_id,
               f.filename AS frame_filename,
               fv.view_type,
               o.category_group, o.category_dnit, o.subcategory_code,
               o.severity, o.confidence,
               ST_X(o.geom) AS lon, ST_Y(o.geom) AS lat,
               o.km_offset_m, o.distance_m, o.est_width_m, o.est_length_m, o.est_area_m2,
               o.ocr_text, o.sign_condition, o.description_pt,
               o.crop_path, o.annotated_path
        FROM occurrences o
        LEFT JOIN frames f ON f.id = o.best_frame_id
        LEFT JOIN frame_views fv ON fv.id = o.best_view_id
        WHERE {' AND '.join(clauses)}
        ORDER BY o.km_offset_m
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    features = []
    for idx, r in enumerate(rows, start=1):
        occ_code = (
            Path(r["crop_path"].replace("\\", "/")).stem.replace("_crop", "")
            if r["crop_path"]
            else f"OCC-{idx:04d}"
        )
        features.append(
            {
                "type": "Feature",
                "id": r["id"],
                "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                "properties": {
                    "id": r["id"],
                    "occ_code": occ_code,
                    "best_frame_id": r["best_frame_id"],
                    "frame_filename": r["frame_filename"],
                    "view_type": r["view_type"],
                    "category_group": r["category_group"],
                    "category_dnit": r["category_dnit"],
                    "subcategory_code": r["subcategory_code"],
                    "severity": r["severity"],
                    "confidence": r["confidence"],
                    "km_offset_m": r["km_offset_m"],
                    "distance_m": r["distance_m"],
                    "est_width_m": r["est_width_m"],
                    "est_length_m": r["est_length_m"],
                    "est_area_m2": r["est_area_m2"],
                    "ocr_text": r["ocr_text"],
                    "sign_condition": r["sign_condition"],
                    "description_pt": r["description_pt"],
                    "crop_url": to_media_url(r["crop_path"]),
                    "annotated_url": to_media_url(r["annotated_path"]),
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


@router.get("/frames")
def get_map_frames(inspection_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.id::text AS id, f.seq_index, f.filename,
                       ST_X(f.geom) AS lon, ST_Y(f.geom) AS lat,
                       f.altitude_m, f.heading_deg, f.speed_kmh, f.km_offset_m,
                       f.weather_flags, f.lens_quality_score, f.vlm_summary_pt,
                       (SELECT count(*) FROM occurrences o WHERE o.best_frame_id = f.id)::int AS occurrence_count
                FROM frames f
                WHERE f.inspection_id = %s
                ORDER BY f.seq_index
                """,
                (inspection_id,),
            )
            rows = cur.fetchall()

    features = [
        {
            "type": "Feature",
            "id": r["id"],
            "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "features": features}
