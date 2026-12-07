"""
Estágio 1 — Ingestão 360°, Telemetria GPS/Heading e Projeção Multi-View Retilínea.

Suporta sequências de fotos 360° equiretangulares (GoPro Max JPG com EXIF/GPano).
Gera 4 vistas retilíneas (front, rear, right, left) com matriz intrínseca K exata,
máscara de teto do veículo (ego-vehicle mask) opcional e manifesto completo + persistência PostGIS.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np

# Permite executar diretamente via `python pipeline/stages/s1_ingest_360.py`
ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.config import DEFAULT_VIEWS, PipelineSettings, ViewSpec, cv_imread, cv_imwrite


# ---------------------------------------------------------------------------
# EXIF / XMP GPano Parser (sem dependências externas pesadas)
# ---------------------------------------------------------------------------

def _parse_exif_and_gpano(path: Path) -> dict[str, Any]:
    with open(path, "rb") as f:
        header = f.read(131072)

    meta: dict[str, Any] = {
        "filename": path.name,
        "camera_make": None,
        "camera_model": None,
        "captured_at": None,
        "lat": None,
        "lon": None,
        "alt": None,
        "projection": "equirectangular",
    }

    # XMP GPano
    xmp_match = re.search(rb"<x:xmpmeta.*?</x:xmpmeta>", header, re.S)
    if xmp_match:
        xmp_txt = xmp_match.group(0).decode("utf-8", "ignore")
        proj = re.search(r"<GPano:ProjectionType>(.*?)</GPano:ProjectionType>", xmp_txt)
        if proj:
            meta["projection"] = proj.group(1).strip()

    # EXIF APP1
    idx = header.find(b"Exif\x00\x00")
    if idx == -1:
        return meta

    tiff = header[idx + 6 :]
    endian = "<" if tiff[:2] == b"II" else ">"

    def u16(o: int) -> int:
        return struct.unpack(endian + "H", tiff[o : o + 2])[0]

    def u32(o: int) -> int:
        return struct.unpack(endian + "I", tiff[o : o + 4])[0]

    def parse_ifd(offset: int) -> dict[int, Any]:
        if offset <= 0 or offset + 2 > len(tiff):
            return {}
        n = u16(offset)
        tags: dict[int, Any] = {}
        for i in range(n):
            e = offset + 2 + i * 12
            if e + 12 > len(tiff):
                break
            tag, typ, cnt = u16(e), u16(e + 2), u32(e + 4)
            val_off = e + 8
            if typ == 2:  # ASCII
                off = val_off if cnt <= 4 else u32(val_off)
                if off + cnt <= len(tiff):
                    tags[tag] = tiff[off : off + cnt].rstrip(b"\x00").decode("ascii", "ignore")
            elif typ == 5:  # RATIONAL
                off = u32(val_off)
                vals = []
                for k in range(cnt):
                    if off + (k + 1) * 8 <= len(tiff):
                        num = u32(off + k * 8)
                        den = u32(off + k * 8 + 4)
                        vals.append(num / den if den else 0.0)
                tags[tag] = vals
            elif typ == 4:
                tags[tag] = u32(val_off)
            elif typ == 3:
                tags[tag] = u16(val_off)
            elif typ == 1:
                tags[tag] = tiff[val_off]
        return tags

    ifd0 = parse_ifd(u32(4))
    meta["camera_make"] = ifd0.get(0x010F)
    meta["camera_model"] = ifd0.get(0x0110)

    dt_str = ifd0.get(0x0132)
    if 0x8769 in ifd0:
        exif_ifd = parse_ifd(ifd0[0x8769])
        dt_str = exif_ifd.get(0x9003) or dt_str

    if dt_str:
        try:
            dt = datetime.strptime(dt_str.strip(), "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc)
            meta["captured_at"] = dt.isoformat()
        except ValueError:
            meta["captured_at"] = None

    if 0x8825 in ifd0:
        gps = parse_ifd(ifd0[0x8825])

        def dms_to_deg(vals: list[float], ref: str) -> float:
            deg = vals[0] + vals[1] / 60.0 + vals[2] / 3600.0
            return -deg if ref in ("S", "W") else deg

        if 2 in gps and 4 in gps and len(gps[2]) == 3 and len(gps[4]) == 3:
            meta["lat"] = dms_to_deg(gps[2], str(gps.get(1, "N")))
            meta["lon"] = dms_to_deg(gps[4], str(gps.get(3, "E")))
        if 6 in gps and gps[6]:
            alt = float(gps[6][0])
            if gps.get(5, 0) == 1:
                alt = -alt
            meta["alt"] = alt

    return meta


# ---------------------------------------------------------------------------
# Geometria Geodésica (Haversine & Azimute / Heading)
# ---------------------------------------------------------------------------

def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.asin(math.sqrt(min(1.0, a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def enrich_trajectory(records: list[dict[str, Any]]) -> None:
    """Calcula km_offset_m, step_dist_m, speed_kmh e heading_deg suavizado."""
    n = len(records)
    cum_dist = 0.0
    for i, rec in enumerate(records):
        rec["seq_index"] = i
        if i == 0 or rec["lat"] is None or records[i - 1]["lat"] is None:
            rec["step_dist_m"] = 0.0
            rec["km_offset_m"] = cum_dist
            rec["speed_kmh"] = 0.0
        else:
            d = haversine_m(records[i - 1]["lat"], records[i - 1]["lon"], rec["lat"], rec["lon"])
            cum_dist += d
            rec["step_dist_m"] = round(d, 3)
            rec["km_offset_m"] = round(cum_dist, 3)
            dt = 0.0
            if rec["captured_at"] and records[i - 1]["captured_at"]:
                t1 = datetime.fromisoformat(records[i - 1]["captured_at"])
                t2 = datetime.fromisoformat(rec["captured_at"])
                dt = (t2 - t1).total_seconds()
            rec["speed_kmh"] = round((d / dt) * 3.6, 2) if dt > 0 else 0.0

    # Heading suavizado via diferença central quando houver deslocamento >= 2.5 m
    headings: list[float | None] = [None] * n
    for i in range(n):
        if records[i]["lat"] is None:
            continue
        i_prev = max(0, i - 1)
        i_next = min(n - 1, i + 1)
        if records[i_prev]["lat"] is None or records[i_next]["lat"] is None:
            continue
        d = haversine_m(
            records[i_prev]["lat"], records[i_prev]["lon"],
            records[i_next]["lat"], records[i_next]["lon"],
        )
        if d >= 2.5:
            headings[i] = bearing_deg(
                records[i_prev]["lat"], records[i_prev]["lon"],
                records[i_next]["lat"], records[i_next]["lon"],
            )

    # Preenche frames parados/lentos herdando o heading válido mais próximo
    first_valid = next((h for h in headings if h is not None), 0.0)
    last_valid = first_valid
    for i in range(n):
        if headings[i] is None:
            headings[i] = last_valid
        else:
            last_valid = headings[i]
        records[i]["heading_deg"] = round(float(headings[i]), 2)


# ---------------------------------------------------------------------------
# Projeção Equiretangular -> Pinhole Retilínea (Pré-calculada)
# ---------------------------------------------------------------------------

def build_equirect_to_pinhole_maps(
    eq_w: int,
    eq_h: int,
    spec: ViewSpec,
) -> tuple[np.ndarray, np.ndarray, dict[str, float]]:
    """
    Constrói tabelas (map_x, map_y) para cv2.remap projetando esfera equiretangular
    em câmera pinhole retilínea com matriz intrínseca K exata (e frustum vertical assimétrico
    para excluir o teto do veículo e excesso de céu sem criar bordas pretas artificiais).
    Convenção:
      - yaw_deg = 0° aponta para o centro da imagem equiretangular (frente do veículo).
      - yaw_deg > 0° gira para a direita.
      - pitch_top_deg > 0° acima do horizonte, pitch_bottom_deg < 0° abaixo do horizonte.
    """
    out_w, out_h = spec.width, spec.height
    fx = (out_w / 2.0) / math.tan(math.radians(spec.hfov_deg) / 2.0)
    cx = (out_w - 1) / 2.0

    # Frustum vertical sem rotação de pitch (plano óptico paralelo ao horizonte):
    # y_top = -tan(pitch_top), y_bottom = -tan(pitch_bottom) no sistema Y-para-baixo
    y_top = -math.tan(math.radians(spec.pitch_top_deg))
    y_bot = -math.tan(math.radians(spec.pitch_bottom_deg))
    fy = (out_h - 1) / (y_bot - y_top)
    cy = -y_top * fy

    xs = (np.arange(out_w, dtype=np.float32) - cx) / fx
    ys = (np.arange(out_h, dtype=np.float32) - cy) / fy
    grid_x, grid_y = np.meshgrid(xs, ys)
    grid_z = np.ones_like(grid_x, dtype=np.float32)

    norm = np.sqrt(grid_x * grid_x + grid_y * grid_y + grid_z * grid_z)
    rx = grid_x / norm
    ry = grid_y / norm
    rz = grid_z / norm

    # Rotação de yaw em torno do eixo vertical Y (yaw positivo -> direita)
    y_rad = math.radians(spec.yaw_deg)
    cyw, syw = math.cos(y_rad), math.sin(y_rad)
    wx = rx * cyw + rz * syw
    wy = ry
    wz = -rx * syw + rz * cyw

    lon = np.arctan2(wx, wz)                      # [-pi, +pi], 0 = frente
    lat = np.arcsin(np.clip(-wy, -1.0, 1.0))      # [+pi/2 (cima), -pi/2 (baixo)]

    map_x = ((lon / math.pi + 1.0) * 0.5 * eq_w).astype(np.float32)
    map_y = ((0.5 - lat / math.pi) * eq_h).astype(np.float32)

    intrinsics = {
        "fx": round(float(fx), 3),
        "fy": round(float(fy), 3),
        "cx": round(float(cx), 3),
        "cy": round(float(cy), 3),
        "hfov_deg": spec.hfov_deg,
        "pitch_top_deg": spec.pitch_top_deg,
        "pitch_bottom_deg": spec.pitch_bottom_deg,
    }
    return map_x, map_y, intrinsics


def compute_sharpness_score(img_bgr: np.ndarray) -> float:
    """
    Calcula variância do Laplaciano na faixa da pista/horizonte (40% a 95% da altura)
    para sinalizar desfoque severo ou obstrução por gotas de chuva na lente.
    """
    h, _ = img_bgr.shape[:2]
    roi = img_bgr[int(h * 0.40) : int(h * 0.95), :]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    return round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2)


# ---------------------------------------------------------------------------
# Persistência Opcional no PostGIS
# ---------------------------------------------------------------------------

def save_manifest_to_postgis(manifest: dict[str, Any], database_url: str, replace: bool = True) -> str:
    import psycopg

    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            if replace:
                cur.execute("DELETE FROM inspections WHERE name = %s", (manifest["inspection_name"],))
            cur.execute(
                """
                INSERT INTO inspections (
                    name, highway_code, captured_at, camera_model,
                    camera_height_m, total_length_m, frame_count,
                    status, source_path
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id::text
                """,
                (
                    manifest["inspection_name"],
                    manifest.get("highway_code"),
                    manifest.get("captured_at"),
                    manifest.get("camera_model", "GoPro Max"),
                    manifest.get("camera_height_m", 1.7),
                    manifest.get("total_length_m", 0.0),
                    manifest.get("frame_count", 0),
                    "stage1_ingested",
                    manifest.get("source_dir"),
                ),
            )
            inspection_id = cur.fetchone()[0]

            for fr in manifest["frames"]:
                lat = fr["lat"] if fr["lat"] is not None else 0.0
                lon = fr["lon"] if fr["lon"] is not None else 0.0
                cur.execute(
                    """
                    INSERT INTO frames (
                        inspection_id, seq_index, filename, captured_at,
                        geom, altitude_m, heading_deg, speed_kmh,
                        km_offset_m, raw_360_path, lens_quality_score
                    )
                    VALUES (
                        %s, %s, %s, %s,
                        ST_SetSRID(ST_MakePoint(%s, %s), 4326),
                        %s, %s, %s, %s, %s, %s
                    )
                    RETURNING id::text
                    """,
                    (
                        inspection_id,
                        fr["seq_index"],
                        fr["filename"],
                        fr.get("captured_at"),
                        lon,
                        lat,
                        fr.get("alt"),
                        fr.get("heading_deg"),
                        fr.get("speed_kmh"),
                        fr.get("km_offset_m", 0.0),
                        fr["raw_360_path"],
                        fr.get("lens_quality_score"),
                    ),
                )
                frame_id = cur.fetchone()[0]
                fr["frame_id"] = frame_id

                for v in fr["views"]:
                    cur.execute(
                        """
                        INSERT INTO frame_views (
                            frame_id, view_type, yaw_deg, pitch_deg, fov_deg,
                            width_px, height_px, image_path, lens_blur_score
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            frame_id,
                            v["view_type"],
                            v["yaw_deg"],
                            v["pitch_deg"],
                            v["fov_deg"],
                            v["width_px"],
                            v["height_px"],
                            v["image_path"],
                            v["lens_blur_score"],
                        ),
                    )
        conn.commit()
    return inspection_id


# ---------------------------------------------------------------------------
# Execução Principal do Estágio 1
# ---------------------------------------------------------------------------

def run_stage1(
    input_dir: Path,
    inspection_name: str,
    output_dir: Path,
    highway_code: str | None = None,
    camera_height_m: float = 1.7,
    mask_roof: bool = True,
    save_db: bool = False,
    database_url: str | None = None,
    jpeg_quality: int = 92,
) -> dict[str, Any]:
    jpg_files = sorted(
        p for p in input_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg"}
    )
    if not jpg_files:
        raise FileNotFoundError(f"Nenhuma foto JPG encontrada em {input_dir}")

    print(f"[Stage 1] Encontradas {len(jpg_files)} fotos 360° em {input_dir}")

    # 1. Lê EXIF/GPS e enriquece trajetória
    records = []
    for p in jpg_files:
        rec = _parse_exif_and_gpano(p)
        rec["raw_360_path"] = str(p.resolve())
        records.append(rec)
    enrich_trajectory(records)

    # 2. Prepara diretórios e pré-calcula tabelas de projeção (uma única vez)
    views_root = output_dir / "views"
    for spec in DEFAULT_VIEWS:
        (views_root / spec.name).mkdir(parents=True, exist_ok=True)

    first_img = cv_imread(jpg_files[0], cv2.IMREAD_COLOR)
    if first_img is None:
        raise RuntimeError(f"Falha ao abrir imagem {jpg_files[0]}")
    eq_h, eq_w = first_img.shape[:2]
    print(f"[Stage 1] Resolução equiretangular detectada: {eq_w}x{eq_h}")

    remap_cache: dict[str, tuple[ViewSpec, np.ndarray, np.ndarray, dict[str, float]]] = {}
    for spec in DEFAULT_VIEWS:
        mx, my, intr = build_equirect_to_pinhole_maps(eq_w, eq_h, spec)
        remap_cache[spec.name] = (spec, mx, my, intr)

    # 3. Projeta todas as fotos
    for idx, (path, rec) in enumerate(zip(jpg_files, records)):
        img = first_img if idx == 0 else cv_imread(path, cv2.IMREAD_COLOR)
        if img is None:
            print(f"[AVISO] Falha ao ler {path.name}, pulando.")
            continue
        if img.shape[1] != eq_w or img.shape[0] != eq_h:
            img = cv2.resize(img, (eq_w, eq_h), interpolation=cv2.INTER_AREA)

        stem = path.stem
        frame_views = []
        sharp_scores = []

        for view_name, (spec, mx, my, intr) in remap_cache.items():
            rect = cv2.remap(
                img,
                mx,
                my,
                interpolation=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_WRAP,
            )
            sharp = compute_sharpness_score(rect)
            sharp_scores.append(sharp)

            out_path = views_root / view_name / f"{stem}_{view_name}.jpg"
            cv_imwrite(out_path, rect, [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])

            frame_views.append(
                {
                    "view_type": view_name,
                    "yaw_deg": spec.yaw_deg,
                    "pitch_deg": spec.pitch_deg,
                    "fov_deg": spec.hfov_deg,
                    "width_px": spec.width,
                    "height_px": spec.height,
                    "intrinsics": intr,
                    "lens_blur_score": sharp,
                    "image_path": str(out_path.resolve()),
                }
            )

        rec["views"] = frame_views
        rec["lens_quality_score"] = round(sum(sharp_scores) / len(sharp_scores), 2) if sharp_scores else 0.0
        if (idx + 1) % 10 == 0 or (idx + 1) == len(jpg_files):
            print(
                f"[Stage 1] {idx + 1}/{len(jpg_files)} processados "
                f"(km={rec['km_offset_m'] / 1000:.3f} km, heading={rec['heading_deg']}°, "
                f"vel={rec['speed_kmh']} km/h)"
            )

    total_length_m = records[-1]["km_offset_m"] if records else 0.0
    manifest: dict[str, Any] = {
        "inspection_name": inspection_name,
        "highway_code": highway_code,
        "captured_at": records[0].get("captured_at"),
        "camera_model": records[0].get("camera_model") or "GoPro Max",
        "camera_height_m": camera_height_m,
        "source_dir": str(input_dir.resolve()),
        "equirect_resolution": [eq_w, eq_h],
        "frame_count": len(records),
        "total_length_m": round(total_length_m, 2),
        "frames": records,
    }

    if save_db:
        db_url = database_url or PipelineSettings().database_url
        insp_id = save_manifest_to_postgis(manifest, db_url)
        manifest["inspection_id"] = insp_id
        print(f"[Stage 1] Salvo no PostGIS com inspection_id={insp_id}")

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "stage1_manifest.json"
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print(
        f"[Stage 1] Concluído! {len(records)} frames ({total_length_m / 1000:.2f} km), "
        f"manifesto em {manifest_path}"
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Estágio 1 — Ingestão 360° e Projeção Multi-View")
    parser.add_argument("--input-dir", type=Path, required=True, help="Pasta com fotos JPG 360°")
    parser.add_argument("--name", type=str, required=True, help="Nome da inspeção (ex: trecho_360_080)")
    parser.add_argument("--highway", type=str, default=None, help="Código da rodovia (ex: BR-020)")
    parser.add_argument("--output-dir", type=Path, default=None, help="Diretório de saída")
    parser.add_argument("--camera-height", type=float, default=1.7, help="Altura da câmera no solo (m)")
    parser.add_argument("--no-roof-mask", action="store_true", help="Não mascarar o teto do veículo")
    parser.add_argument("--save-db", action="store_true", help="Persistir no PostgreSQL/PostGIS")
    parser.add_argument("--database-url", type=str, default=None, help="URL de conexão PostgreSQL")
    args = parser.parse_args()

    settings = PipelineSettings()
    out_dir = args.output_dir or (settings.processed_dir / args.name)

    run_stage1(
        input_dir=args.input_dir,
        inspection_name=args.name,
        output_dir=out_dir,
        highway_code=args.highway,
        camera_height_m=args.camera_height,
        mask_roof=not args.no_roof_mask,
        save_db=args.save_db,
        database_url=args.database_url,
    )


if __name__ == "__main__":
    main()
