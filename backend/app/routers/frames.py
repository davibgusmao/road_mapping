from pathlib import Path
from fastapi import APIRouter, HTTPException
from backend.app.core.config import to_media_url
from backend.app.core.db import get_conn

router = APIRouter(prefix="/api", tags=["frames_occurrences"])


@router.get("/inspections/{inspection_id}/frames")
def list_inspection_frames(inspection_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.id::text AS id, f.seq_index, f.filename, f.captured_at,
                       ST_Y(f.geom) AS lat, ST_X(f.geom) AS lon,
                       f.heading_deg, f.speed_kmh, f.km_offset_m,
                       f.weather_flags, f.lens_quality_score, f.vlm_summary_pt,
                       fv_front.image_path AS front_path,
                       (SELECT count(*) FROM occurrences o WHERE o.best_frame_id = f.id)::int AS occurrence_count
                FROM frames f
                LEFT JOIN frame_views fv_front ON fv_front.frame_id = f.id AND fv_front.view_type = 'front'
                WHERE f.inspection_id = %s
                ORDER BY f.seq_index
                """,
                (inspection_id,),
            )
            rows = cur.fetchall()

    items = []
    for r in rows:
        item = dict(r)
        item["front_url"] = to_media_url(item.pop("front_path", None))
        items.append(item)
    return {"items": items}


@router.get("/frames/{frame_id}")
def get_frame_detail(frame_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, inspection_id::text AS inspection_id,
                       seq_index, filename, captured_at,
                       ST_Y(geom) AS lat, ST_X(geom) AS lon,
                       altitude_m, heading_deg, speed_kmh, km_offset_m,
                       raw_360_path, weather_flags, lens_quality_score,
                       vlm_summary_pt, vlm_structured
                FROM frames
                WHERE id = %s
                """,
                (frame_id,),
            )
            fr = cur.fetchone()
            if not fr:
                raise HTTPException(status_code=404, detail="Frame não encontrado")

            cur.execute(
                """
                SELECT id::text AS id, view_type, yaw_deg, pitch_deg, fov_deg,
                       width_px, height_px, image_path, lens_blur_score
                FROM frame_views
                WHERE frame_id = %s
                ORDER BY view_type
                """,
                (frame_id,),
            )
            views = []
            for v in cur.fetchall():
                vd = dict(v)
                vd["image_url"] = to_media_url(vd.pop("image_path", None))
                views.append(vd)

            cur.execute(
                """
                SELECT id::text AS id, category_group, category_dnit, subcategory_code,
                       severity, confidence, distance_m, est_area_m2, ocr_text,
                       sign_condition, description_pt, crop_path, annotated_path
                FROM occurrences
                WHERE best_frame_id = %s
                ORDER BY severity DESC
                """,
                (frame_id,),
            )
            occs = []
            for idx, o in enumerate(cur.fetchall(), start=1):
                od = dict(o)
                od["occ_code"] = (
                    Path(od["crop_path"].replace("\\", "/")).stem.replace("_crop", "")
                    if od.get("crop_path")
                    else f"OCC-{idx:04d}"
                )
                od["crop_url"] = to_media_url(od.pop("crop_path", None))
                od["annotated_url"] = to_media_url(od.pop("annotated_path", None))
                occs.append(od)

    out = dict(fr)
    out["raw_360_url"] = to_media_url(out.pop("raw_360_path", None))
    out["views"] = views
    out["occurrences"] = occs
    return out


@router.get("/occurrences/{occurrence_id}")
def get_occurrence_detail(occurrence_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT o.id::text AS id, o.inspection_id::text AS inspection_id,
                       o.best_frame_id::text AS best_frame_id,
                       f.filename AS frame_filename, f.raw_360_path,
                       fv.view_type,
                       o.category_group, o.category_dnit, o.subcategory_code,
                       o.severity, o.confidence,
                       ST_Y(o.geom) AS lat, ST_X(o.geom) AS lon,
                       o.km_offset_m, o.distance_m, o.est_width_m, o.est_length_m, o.est_area_m2,
                       o.bbox_norm, o.ocr_text, o.sign_condition, o.description_pt,
                       o.crop_path, o.annotated_path, o.evidence_frame_ids, o.verified_by_vlm
                FROM occurrences o
                LEFT JOIN frames f ON f.id = o.best_frame_id
                LEFT JOIN frame_views fv ON fv.id = o.best_view_id
                WHERE o.id = %s
                """,
                (occurrence_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Ocorrência não encontrada")

    out = dict(row)
    out["occ_code"] = (
        Path(out["crop_path"].replace("\\", "/")).stem.replace("_crop", "")
        if out.get("crop_path")
        else "OCC"
    )
    out["crop_url"] = to_media_url(out.pop("crop_path", None))
    out["annotated_url"] = to_media_url(out.pop("annotated_path", None))
    out["raw_360_url"] = to_media_url(out.pop("raw_360_path", None))
    return out
