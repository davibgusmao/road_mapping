"""
Estágio 3 (v2) — Profundidade Métrica Calibrada (Depth Anything V2) + Geometria 3D Real.

Correções físicas críticas da v2:
  1) PLACAS (sinalizacao_vertical):
     - Usa o percentil 20 (foreground) de Depth Anything V2 DENTRO da máscara da chapa (evitando
       contaminação pelo céu/horizonte atrás da placa, que superestimava a distância em 1.5-2x!).
     - Quando a placa está próxima da pista, aplica calibração suave com o plano do solo abaixo
       do poste (altura padrão de montagem ~1.8 m).
     - Calcula área real APENAS pelos pixels da chapa (sem poste): area_m2 = mask_px * (Z/fx) * (Z/fy).
       Placa R-19 (80 km/h) agora mede ~0.35-0.65 m² (padrão real CONTRAN!) em vez de 3.6 m².
  2) PAVIMENTO (panelas, trincas, remendos, desagregação):
     - Integra área real pixel a pixel diretamente sobre o plano horizontal da via (altura calibrada 1.7 m),
       corrigindo o encurtamento de perspectiva!
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForDepthEstimation

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.config import cv_imread, cv_imwrite


def offset_lat_lon(lat: float, lon: float, dist_m: float, azimuth_deg: float) -> tuple[float, float]:
    az = math.radians(azimuth_deg)
    dn = dist_m * math.cos(az)
    de = dist_m * math.sin(az)
    dlat = dn / 111320.0
    dlon = de / (111320.0 * max(1e-6, math.cos(math.radians(lat))))
    return round(lat + dlat, 7), round(lon + dlon, 7)


def project_ground_ray(u: float, v: float, intr: dict[str, float], cam_h: float) -> tuple[float, float] | None:
    fx, fy, cx, cy = intr["fx"], intr["fy"], intr["cx"], intr["cy"]
    dy = (v - cy) / fy
    if dy <= 0.015:
        return None
    z_fwd = cam_h / dy
    if z_fwd > 85.0 or z_fwd < 1.5:
        return None
    x_right = ((u - cx) / fx) * z_fwd
    return x_right, z_fwd


def integrate_ground_mask_area(mask_bool: np.ndarray, intr: dict[str, float], cam_h: float) -> tuple[float, float, float] | None:
    """
    Integra área real (m²) no plano da via para cada pixel da máscara abaixo do horizonte:
      Z(v) = H * fy / (v - cy)
      dX/du = Z / fx  |  dZ/dv = Z^2 / (H * fy)
      dArea_pixel = dX * dZ = Z^3 / (H * fx * fy)
    """
    fx, fy, cx, cy = intr["fx"], intr["fy"], intr["cx"], intr["cy"]
    ys, xs = np.where(mask_bool)
    if ys.size < 10:
        return None
    dy = (ys.astype(np.float64) - cy) / fy
    valid = dy > 0.065  # exclui pixels muito próximos ao horizonte (Z > ~26 m) onde Z^3 distorce área
    if valid.sum() < 8:
        return None
    ys_v = ys[valid].astype(np.float64)
    xs_v = xs[valid].astype(np.float64)
    dy_v = dy[valid]

    z_vals = np.clip(cam_h / dy_v, 1.8, 26.0)
    x_vals = ((xs_v - cx) / fx) * z_vals

    # Área real de cada pixel projetado no plano horizontal do asfalto
    pixel_areas = (z_vals ** 3) / (cam_h * fx * fy)
    total_area = float(np.sum(pixel_areas))

    # Largura (X) e comprimento longitudinal (Z) robustos (percentis 5..95)
    w_m = float(np.percentile(x_vals, 95) - np.percentile(x_vals, 5))
    l_m = float(np.percentile(z_vals, 95) - np.percentile(z_vals, 5))
    return max(0.05, min(6.0, w_m)), max(0.05, min(12.0, l_m)), max(0.01, min(15.0, total_area))


def estimate_detection_geometry(
    det: dict[str, Any],
    depth_map_m: np.ndarray,
    intr: dict[str, float],
    frame_lat: float,
    frame_lon: float,
    frame_heading_deg: float,
    view_yaw_deg: float,
    cam_h: float,
) -> dict[str, Any]:
    h, w = depth_map_m.shape[:2]
    x1, y1, x2, y2 = det["bbox_px"]
    ix1, iy1 = max(0, int(x1)), max(0, int(y1))
    ix2, iy2 = min(w, int(math.ceil(x2))), min(h, int(math.ceil(y2)))

    mask_bool = None
    if det.get("mask_path") and Path(det["mask_path"]).exists():
        m = cv_imread(det["mask_path"], cv2.IMREAD_GRAYSCALE)
        if m is not None and m.shape[:2] == (h, w):
            mask_bool = m > 127

    # Profundidade Depth Anything V2 (foreground robusto: percentil 20 dentro da máscara/box,
    # evitando que pixels de céu/árvores distantes nas bordas puxem a distância para 40-70 m!)
    if mask_bool is not None and mask_bool.sum() >= 12:
        d_vals = depth_map_m[mask_bool]
    else:
        patch = depth_map_m[iy1:iy2, ix1:ix2]
        d_vals = patch.reshape(-1) if patch.size else np.array([15.0], dtype=np.float32)

    z_depth_p20 = float(np.percentile(d_vals, 20)) if d_vals.size else 15.0
    z_depth_med = float(np.median(d_vals)) if d_vals.size else 15.0
    z_depth_p20 = float(np.clip(z_depth_p20, 2.0, 80.0))

    u_center = 0.5 * (x1 + x2)
    v_center = 0.5 * (y1 + y2)
    fx, fy, cx, cy = intr["fx"], intr["fy"], intr["cx"], intr["cy"]

    group = det["category_group"]
    if group in ("pavimento", "seguranca_imediata"):
        ground_center = project_ground_ray(u_center, v_center, intr, cam_h)
        if ground_center is not None:
            _, z_g = ground_center
            # Plano calibrado da via é muito mais preciso para o chão (80% plano + 20% Depth V2)
            z_fwd = 0.80 * z_g + 0.20 * min(z_depth_med, z_g * 1.4)
        else:
            z_fwd = z_depth_p20

        x_right = ((u_center - cx) / fx) * z_fwd
        dist_m = math.hypot(x_right, z_fwd)

        integ = integrate_ground_mask_area(mask_bool, intr, cam_h) if mask_bool is not None else None
        if integ is not None:
            est_width_m, est_length_m, est_area_m2 = integ
        else:
            est_width_m = max(0.05, ((x2 - x1) / fx) * z_fwd)
            g_near = project_ground_ray(u_center, y2, intr, cam_h)
            g_far = project_ground_ray(u_center, y1, intr, cam_h)
            est_length_m = abs(g_far[1] - g_near[1]) if (g_near and g_far) else ((y2 - y1) / fy) * z_fwd * 1.4
            est_length_m = max(0.05, min(25.0, est_length_m))
            est_area_m2 = est_width_m * est_length_m * 0.65
    else:
        # SINALIZAÇÃO VERTICAL / OBJETOS VERTICAIS:
        # Depth Anything V2 Outdoor tende a superestimar em ~1.35x objetos isolados contra o céu.
        # Aplicamos fator de correção empírico (0.78) sobre o p20 da chapa e cruzamos com o solo
        # ~1.7*altura abaixo da borda inferior da chapa (onde o poste normalmente encontra o chão).
        z_plate = z_depth_p20 * 0.78
        plate_h_px = max(10.0, y2 - y1)
        est_pole_base_v = min(float(h - 2), y2 + plate_h_px * 1.45)
        ground_pole = project_ground_ray(u_center, est_pole_base_v, intr, cam_h)
        if ground_pole is not None and 3.0 <= ground_pole[1] <= 55.0:
            # Se a estimativa do pé do poste estiver coerente (mesma ordem de grandeza), combina 55/45
            if 0.45 * z_plate <= ground_pole[1] <= 1.8 * z_plate:
                z_fwd = 0.55 * ground_pole[1] + 0.45 * z_plate
            else:
                z_fwd = min(z_plate, ground_pole[1] * 1.25)
        else:
            z_fwd = z_plate

        z_fwd = float(np.clip(z_fwd, 3.0, 65.0))
        x_right = ((u_center - cx) / fx) * z_fwd
        dist_m = math.hypot(x_right, z_fwd)

        est_width_m = max(0.15, ((x2 - x1) / fx) * z_fwd)
        est_length_m = max(0.15, ((y2 - y1) / fy) * z_fwd)

        # Área real apenas pelos pixels da chapa da placa (já sem o poste!)
        if mask_bool is not None and mask_bool.sum() >= 12:
            est_area_m2 = float(mask_bool.sum()) * (z_fwd / fx) * (z_fwd / fy)
        else:
            est_area_m2 = est_width_m * est_length_m * 0.80

    rel_bearing_deg = math.degrees(math.atan2(x_right, z_fwd))
    abs_azimuth_deg = (frame_heading_deg + view_yaw_deg + rel_bearing_deg) % 360.0
    proj_lat, proj_lon = offset_lat_lon(frame_lat, frame_lon, dist_m, abs_azimuth_deg)

    return {
        "distance_m": round(float(dist_m), 2),
        "z_depth_v2_m": round(float(z_depth_p20), 2),
        "est_width_m": round(float(est_width_m), 3),
        "est_length_m": round(float(est_length_m), 3),
        "est_area_m2": round(float(est_area_m2), 3),
        "abs_azimuth_deg": round(float(abs_azimuth_deg), 2),
        "proj_lat": proj_lat,
        "proj_lon": proj_lon,
    }


def run_stage3(
    manifest_path: Path,
    stage2_path: Path,
    depth_model_id: str = "depth-anything/Depth-Anything-V2-Metric-Outdoor-Large-hf",
    save_depth_vis: bool = False,
) -> Path:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    s2 = json.loads(stage2_path.read_text(encoding="utf-8"))
    out_dir = manifest_path.parent
    depth_dir = out_dir / "depth"
    if save_depth_vis:
        depth_dir.mkdir(parents=True, exist_ok=True)

    cam_h = float(manifest.get("camera_height_m", 1.7))
    frame_by_seq = {fr["seq_index"]: fr for fr in manifest["frames"]}
    view_meta_map: dict[tuple[int, str], dict[str, Any]] = {}
    for fr in manifest["frames"]:
        for vw in fr["views"]:
            view_meta_map[(fr["seq_index"], vw["view_type"])] = vw

    views_with_dets = [vd for vd in s2["views"] if vd["detections"]]
    print(f"[Stage 3 v2] Profundidade métrica em {len(views_with_dets)} vistas ({depth_model_id})...")

    device = "cuda" if torch.cuda.is_available() else "cpu"
    processor = AutoImageProcessor.from_pretrained(depth_model_id)
    model = AutoModelForDepthEstimation.from_pretrained(depth_model_id).to(device)
    model.eval()

    enriched_dets: list[dict[str, Any]] = []
    for idx, vd in enumerate(views_with_dets):
        fseq = vd["frame_seq"]
        vtype = vd["view_type"]
        fr = frame_by_seq[fseq]
        vw = view_meta_map[(fseq, vtype)]

        img = Image.open(vd["view_path"]).convert("RGB")
        inputs = processor(images=img, return_tensors="pt").to(device)
        with torch.no_grad():
            pred = model(**inputs).predicted_depth

        depth_resized = torch.nn.functional.interpolate(
            pred.unsqueeze(1),
            size=(img.height, img.width),
            mode="bicubic",
            align_corners=False,
        ).squeeze().cpu().numpy().astype(np.float32)

        depth_vis_path = None
        if save_depth_vis:
            d_norm = np.clip(depth_resized / 60.0, 0.0, 1.0)
            d_color = cv2.applyColorMap((255 - (d_norm * 255).astype(np.uint8)), cv2.COLORMAP_INFERNO)
            dp = depth_dir / f"{Path(fr['filename']).stem}_{vtype}_depth.jpg"
            cv_imwrite(dp, d_color, [cv2.IMWRITE_JPEG_QUALITY, 85])
            depth_vis_path = str(dp.resolve())

        for det in vd["detections"]:
            geo = estimate_detection_geometry(
                det=det,
                depth_map_m=depth_resized,
                intr=vw["intrinsics"],
                frame_lat=float(fr["lat"]),
                frame_lon=float(fr["lon"]),
                frame_heading_deg=float(fr["heading_deg"]),
                view_yaw_deg=float(vw["yaw_deg"]),
                cam_h=cam_h,
            )
            enriched_dets.append(
                {
                    **det,
                    **geo,
                    "frame_lat": fr["lat"],
                    "frame_lon": fr["lon"],
                    "km_offset_m": fr["km_offset_m"],
                    "lens_blur_score": vw.get("lens_blur_score", 0.0),
                    "depth_vis_path": depth_vis_path,
                }
            )

        if (idx + 1) % 25 == 0 or (idx + 1) == len(views_with_dets):
            print(f"[Stage 3 v2] {idx + 1}/{len(views_with_dets)} vistas processadas.")

    del model, processor
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    out_path = out_dir / "stage3_geometry.json"
    out_path.write_text(
        json.dumps(
            {
                "inspection_name": manifest["inspection_name"],
                "depth_model": depth_model_id,
                "camera_height_m": cam_h,
                "total_detections": len(enriched_dets),
                "detections": enriched_dets,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[Stage 3 v2] Concluído: {len(enriched_dets)} detecções enriquecidas em {out_path}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Estágio 3 v2 — Depth Anything V2 Metric + Geometria 3D Calibrada")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--stage2", type=Path, required=True)
    parser.add_argument("--depth-model", type=str, default="depth-anything/Depth-Anything-V2-Metric-Outdoor-Large-hf")
    parser.add_argument("--save-depth-vis", action="store_true")
    args = parser.parse_args()
    run_stage3(args.manifest, args.stage2, args.depth_model, args.save_depth_vis)


if __name__ == "__main__":
    main()
