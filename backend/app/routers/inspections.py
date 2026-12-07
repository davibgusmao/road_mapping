from fastapi import APIRouter, HTTPException
from backend.app.core.db import get_conn

router = APIRouter(prefix="/api/inspections", tags=["inspections"])


@router.get("")
def list_inspections():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    i.id::text AS id,
                    i.name,
                    i.highway_code,
                    i.captured_at,
                    i.camera_model,
                    i.camera_height_m,
                    i.total_length_m,
                    i.frame_count,
                    i.weather_summary,
                    i.status,
                    i.created_at,
                    (SELECT count(*) FROM occurrences o WHERE o.inspection_id = i.id) AS occurrence_count,
                    (SELECT round(avg(rs.condition_index)::numeric, 1)
                     FROM road_segments rs WHERE rs.inspection_id = i.id AND rs.scale_m = 100) AS avg_condition_index,
                    (SELECT r.id::text FROM reports r WHERE r.inspection_id = i.id ORDER BY r.generated_at DESC LIMIT 1) AS latest_report_id
                FROM inspections i
                ORDER BY i.created_at DESC
                """
            )
            rows = cur.fetchall()
    return {"items": rows}


@router.get("/{inspection_id}")
def get_inspection(inspection_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, name, highway_code, captured_at, camera_model,
                       camera_height_m, total_length_m, frame_count, weather_summary,
                       status, created_at, updated_at
                FROM inspections
                WHERE id = %s
                """,
                (inspection_id,),
            )
            insp = cur.fetchone()
            if not insp:
                raise HTTPException(status_code=404, detail="Inspeção não encontrada")

            cur.execute(
                """
                SELECT category_group, category_dnit, severity, count(*)::int AS count
                FROM occurrences
                WHERE inspection_id = %s
                GROUP BY 1, 2, 3
                ORDER BY 1, 4 DESC
                """,
                (inspection_id,),
            )
            breakdown = cur.fetchall()

            cur.execute(
                """
                SELECT scale_m, count(*)::int AS count,
                       round(avg(condition_index)::numeric, 1)::float AS avg_index,
                       min(condition_index)::float AS min_index
                FROM road_segments
                WHERE inspection_id = %s
                GROUP BY scale_m
                ORDER BY scale_m
                """,
                (inspection_id,),
            )
            seg_stats = cur.fetchall()

    return {**insp, "occurrence_breakdown": breakdown, "segment_stats": seg_stats}
