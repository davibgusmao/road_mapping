from pathlib import Path
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from backend.app.core.config import resolve_data_path
from backend.app.core.db import get_conn

router = APIRouter(prefix="/api", tags=["reports"])


@router.get("/inspections/{inspection_id}/reports")
def list_inspection_reports(inspection_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, inspection_id::text AS inspection_id,
                       generated_at, model_used, summary_json,
                       (pdf_path IS NOT NULL) AS has_pdf,
                       (html_path IS NOT NULL) AS has_html,
                       (geojson_path IS NOT NULL) AS has_geojson,
                       (kml_path IS NOT NULL) AS has_kml,
                       (csv_path IS NOT NULL) AS has_csv
                FROM reports
                WHERE inspection_id = %s
                ORDER BY generated_at DESC
                """,
                (inspection_id,),
            )
            rows = cur.fetchall()
    return {"items": rows}


@router.get("/reports/{report_id}")
def get_report(report_id: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, inspection_id::text AS inspection_id,
                       generated_at, model_used, summary_json, markdown_body,
                       pdf_path, html_path, geojson_path, kml_path, csv_path
                FROM reports
                WHERE id = %s
                """,
                (report_id,),
            )
            r = cur.fetchone()
            if not r:
                raise HTTPException(status_code=404, detail="Relatório não encontrado")

    return {
        "id": r["id"],
        "inspection_id": r["inspection_id"],
        "generated_at": r["generated_at"],
        "model_used": r["model_used"],
        "summary_json": r["summary_json"],
        "markdown_body": r["markdown_body"],
        "downloads": {
            fmt: f"/api/reports/{r['id']}/download/{fmt}"
            for fmt in ("pdf", "html", "geojson", "kml", "csv")
            if resolve_data_path(r.get(f"{fmt}_path")) is not None
        },
    }


@router.get("/reports/{report_id}/download/{fmt}")
def download_report_artifact(report_id: str, fmt: str):
    col_map = {
        "pdf": ("pdf_path", "application/pdf"),
        "html": ("html_path", "text/html; charset=utf-8"),
        "geojson": ("geojson_path", "application/geo+json"),
        "kml": ("kml_path", "application/vnd.google-earth.kml+xml"),
        "csv": ("csv_path", "text/csv; charset=utf-8"),
    }
    if fmt not in col_map:
        raise HTTPException(status_code=400, detail=f"Formato inválido: {fmt}")
    col, mime = col_map[fmt]

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT {col} FROM reports WHERE id = %s", (report_id,))
            row = cur.fetchone()
            if not row or not row[col]:
                raise HTTPException(status_code=404, detail=f"Arquivo {fmt} não disponível")
            fpath = resolve_data_path(row[col])
            if fpath is None:
                raise HTTPException(status_code=404, detail=f"Arquivo {fmt} não encontrado em disco")

    return FileResponse(path=fpath, media_type=mime, filename=fpath.name)
