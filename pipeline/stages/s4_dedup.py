"""
Estágio 4 (v2) — Deduplicação Geoespacial, Best-Shot e Geração de Evidências LIMPAS.

Correção crítica da v2:
  - NUNCA pinta máscara colorida sobre a imagem enviada ao VLM (vlm_ctx_path usa apenas um
    retângulo fino vazado de 2 px, preservando 100% as cores reais da placa e do asfalto!).
  - A imagem anotada de exibição (annotated_path) usa contorno fino da máscara SAM + caixa limpa,
    sem cobrir ou alterar a cor do objeto.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.config import cv_imread, cv_imwrite
from pipeline.stages.s1_ingest_360 import haversine_m


# Raios calibrados (9 m em placas evita fundir placas vizinhas no mesmo trecho!)
CLUSTER_RADIUS_M: dict[str, float] = {
    "pavimento": 12.0,
    "sinalizacao_vertical": 9.0,
    "seguranca_imediata": 14.0,
    "drenagem": 16.0,
    "outros": 14.0,
}

VIEW_PRIORITY: dict[str, float] = {
    "front": 1.18,
    "right": 1.16,
    "side_right": 1.14,
    "left": 1.08,
    "side_left": 1.05,
    "rear": 0.90,
}


def compute_best_shot_score(det: dict[str, Any]) -> float:
    x1, y1, x2, y2 = det["bbox_px"]
    bbox_area = max(1.0, (x2 - x1) * (y2 - y1))
    dist = float(det.get("distance_m", 25.0))
    sharp = float(det.get("lens_blur_score", 50.0))
    v_prio = VIEW_PRIORITY.get(det.get("view_type", "front"), 1.0)
    # Prioriza fortemente detectores especialistas (YOLO) sobre Grounding DINO genérico
    det_bonus = 1.25 if det.get("detector", "").startswith(("rdd", "pothole", "yolo_sign")) else 1.0
    return (
        float(det["score"])
        * det_bonus
        * (bbox_area ** 0.32)
        * (1.0 / (1.0 + dist / 18.0))
        * (0.7 + 0.3 * min(sharp, 250.0) / 250.0)
        * v_prio
    )


def compute_road_side(det: dict[str, Any]) -> str:
    """Determina o lado da rodovia ('right' ou 'left') em relação ao sentido de deslocamento do veículo."""
    # abs_azimuth_deg relativo ao heading do veículo: calculamos via vetor frame -> proj ou view_type
    vtype = det.get("view_type", "front")
    if vtype in ("right", "side_right"):
        return "right"
    if vtype in ("left", "side_left"):
        return "left"
    # Para front/rear, usa posição horizontal do centro da bbox (em front: x > W/2 é direita; em rear: x < W/2 é direita!)
    bx = det["bbox_px"]
    cx = 0.5 * (bx[0] + bx[2])
    is_right_in_img = cx >= 640.0
    if vtype == "rear":
        return "left" if is_right_in_img else "right"
    return "right" if is_right_in_img else "left"


def cluster_group_detections(dets: list[dict[str, Any]], group: str, base_radius_m: float) -> list[list[dict[str, Any]]]:
    """
    Agrupamento guloso ancorado em centroide (ZERO encadeamento em cadeia!):
      - Ordena pelas detecções de maior qualidade/menor distância primeiro (sementes confiáveis).
      - Uma detecção só entra num cluster se estiver dentro do raio adaptativo da SEMENTE do cluster
        (mesmo lado da via para placas), evitando fundir placas distintas a 50-100m em cadeia.
    """
    if not dets:
        return []

    ranked = sorted(dets, key=compute_best_shot_score, reverse=True)
    clusters: list[tuple[dict[str, Any], str, list[dict[str, Any]]]] = []

    for det in ranked:
        side = compute_road_side(det)
        lat1, lon1 = det["proj_lat"], det["proj_lon"]
        d1 = float(det.get("distance_m", 15.0))

        matched_idx = None
        best_dist = 1e9
        for idx, (seed, seed_side, _) in enumerate(clusters):
            if group == "sinalizacao_vertical" and side != seed_side:
                continue
            d_seed = float(seed.get("distance_m", 15.0))
            rad = min(32.0, max(16.0, 0.45 * max(d1, d_seed))) if group == "sinalizacao_vertical" else base_radius_m
            dg = haversine_m(lat1, lon1, seed["proj_lat"], seed["proj_lon"])
            if dg <= rad and dg < best_dist:
                best_dist = dg
                matched_idx = idx

        if matched_idx is not None:
            clusters[matched_idx][2].append(det)
        else:
            clusters.append((det, side, [det]))

    return [members for _, _, members in clusters]


def save_evidences_clean(
    best: dict[str, Any],
    occ_code: str,
    crops_dir: Path,
    ann_dir: Path,
    ctx_dir: Path,
) -> tuple[str, str, str]:
    img = cv_imread(best["view_path"], cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"Não foi possível abrir {best['view_path']}")
    h, w = img.shape[:2]
    x1, y1, x2, y2 = best["bbox_px"]
    bw, bh = x2 - x1, y2 - y1

    # 1. Crop 100% LIMPO (margem +40% de contexto, upscale suave se pequeno para OCR/VLM)
    pad_x = max(28.0, bw * 0.40)
    pad_y = max(28.0, bh * 0.40)
    cx1 = max(0, int(math.floor(x1 - pad_x)))
    cy1 = max(0, int(math.floor(y1 - pad_y)))
    cx2 = min(w, int(math.ceil(x2 + pad_x)))
    cy2 = min(h, int(math.ceil(y2 + pad_y)))
    crop = img[cy1:cy2, cx1:cx2]
    if max(crop.shape[:2]) < 220:
        scale = min(3.5, 280.0 / max(1, max(crop.shape[:2])))
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    crop_path = crops_dir / f"{occ_code}_crop.jpg"
    cv_imwrite(crop_path, crop, [cv2.IMWRITE_JPEG_QUALITY, 95])

    # 2. Contexto LIMPO para o VLM: apenas caixa fina vazada verde-limão (ZERO preenchimento!)
    vlm_ctx = img.copy()
    cv2.rectangle(vlm_ctx, (max(0, int(x1) - 3), max(0, int(y1) - 3)), (min(w - 1, int(x2) + 3), min(h - 1, int(y2) + 3)), (0, 255, 0), 2)
    ctx_path = ctx_dir / f"{occ_code}_vlm_ctx.jpg"
    cv_imwrite(ctx_path, vlm_ctx, [cv2.IMWRITE_JPEG_QUALITY, 92])

    # 3. Imagem anotada para UI/Relatório: contorno fino da máscara (não preenchido!) + caixa + rótulo
    ann = img.copy()
    box_color = (0, 220, 255) if best["category_group"] == "sinalizacao_vertical" else (0, 90, 255)
    if best.get("mask_path") and Path(best["mask_path"]).exists():
        m = cv_imread(best["mask_path"], cv2.IMREAD_GRAYSCALE)
        if m is not None and m.shape[:2] == (h, w):
            contours, _ = cv2.findContours((m > 127).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(ann, contours, -1, (0, 255, 180), 2)

    cv2.rectangle(ann, (int(x1), int(y1)), (int(x2), int(y2)), box_color, 2)
    label_txt = f"{occ_code} | {best['category_dnit']} ({best['distance_m']:.1f}m, {best['est_area_m2']:.2f}m2)"
    cv2.putText(ann, label_txt, (max(6, int(x1)), max(24, int(y1) - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(ann, label_txt, (max(6, int(x1)), max(24, int(y1) - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.58, box_color, 2, cv2.LINE_AA)

    ann_path = ann_dir / f"{occ_code}_annotated.jpg"
    cv_imwrite(ann_path, ann, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return str(crop_path.resolve()), str(ann_path.resolve()), str(ctx_path.resolve())


def run_stage4(manifest_path: Path, stage3_path: Path) -> Path:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    s3 = json.loads(stage3_path.read_text(encoding="utf-8"))
    out_dir = manifest_path.parent
    crops_dir = out_dir / "occurrences" / "crops"
    ann_dir = out_dir / "occurrences" / "annotated"
    ctx_dir = out_dir / "occurrences" / "vlm_ctx"
    for d in (crops_dir, ann_dir, ctx_dir):
        d.mkdir(parents=True, exist_ok=True)

    dets = s3["detections"]
    by_group: dict[str, list[dict[str, Any]]] = {}
    for d in dets:
        by_group.setdefault(d["category_group"], []).append(d)

    candidates: list[dict[str, Any]] = []
    occ_counter = 0

    for group, group_dets in sorted(by_group.items()):
        radius = CLUSTER_RADIUS_M.get(group, 14.0)
        for cluster in cluster_group_detections(group_dets, group, radius):
            occ_counter += 1
            occ_code = f"OCC-{occ_counter:04d}"
            cluster_sorted = sorted(cluster, key=compute_best_shot_score, reverse=True)
            best = cluster_sorted[0]

            crop_path, ann_path, ctx_path = save_evidences_clean(best, occ_code, crops_dir, ann_dir, ctx_dir)

            # Gera um backup-shot de vista/frame diferente (ex.: vista 'rear' vendo a frente da placa do canteiro
            # quando o 'front' só via as costas escuras da placa!)
            backup_shot = None
            if len(cluster_sorted) > 1:
                alt = next(
                    (c for c in cluster_sorted[1:] if c["view_type"] != best["view_type"]),
                    cluster_sorted[1],
                )
                b_crop, b_ann, b_ctx = save_evidences_clean(alt, f"{occ_code}_alt", crops_dir, ann_dir, ctx_dir)
                backup_shot = {
                    "frame_seq": alt["frame_seq"],
                    "frame_filename": alt["frame_filename"],
                    "view_type": alt["view_type"],
                    "bbox_norm": alt["bbox_norm"],
                    "distance_m": alt["distance_m"],
                    "est_width_m": alt["est_width_m"],
                    "est_length_m": alt["est_length_m"],
                    "est_area_m2": alt["est_area_m2"],
                    "crop_path": b_crop,
                    "annotated_path": b_ann,
                    "vlm_ctx_path": b_ctx,
                }

            # Posição GPS ponderada por 1 / dist² (dá 25x mais peso a uma detecção a 10m do que a 50m!)
            weights = [1.0 / (max(3.0, float(c.get("distance_m", 20.0))) ** 2) for c in cluster]
            w_sum = sum(weights) or 1.0
            med_lat = round(sum(c["proj_lat"] * w for c, w in zip(cluster, weights)) / w_sum, 7)
            med_lon = round(sum(c["proj_lon"] * w for c, w in zip(cluster, weights)) / w_sum, 7)
            road_side = compute_road_side(best)
            evidences = [
                {
                    "det_id": c["det_id"],
                    "frame_seq": c["frame_seq"],
                    "frame_filename": c["frame_filename"],
                    "view_type": c["view_type"],
                    "detector": c.get("detector"),
                    "score": c["score"],
                    "distance_m": c["distance_m"],
                }
                for c in cluster_sorted
            ]

            candidates.append(
                {
                    "occ_code": occ_code,
                    "category_group": group,
                    "category_dnit": best["category_dnit"],
                    "raw_label": best["raw_label"],
                    "detector": best.get("detector"),
                    "confidence": best["score"],
                    "best_frame_seq": best["frame_seq"],
                    "best_frame_filename": best["frame_filename"],
                    "best_view_type": best["view_type"],
                    "best_view_path": best["view_path"],
                    "bbox_px": best["bbox_px"],
                    "bbox_norm": best["bbox_norm"],
                    "proj_lat": med_lat,
                    "proj_lon": med_lon,
                    "road_side": road_side,
                    "km_offset_m": best["km_offset_m"],
                    "distance_m": best["distance_m"],
                    "est_width_m": best["est_width_m"],
                    "est_length_m": best["est_length_m"],
                    "est_area_m2": best["est_area_m2"],
                    "crop_path": crop_path,
                    "annotated_path": ann_path,
                    "vlm_ctx_path": ctx_path,
                    "backup_shot": backup_shot,
                    "evidence_count": len(cluster),
                    "evidence_frames": evidences,
                }
            )

    candidates.sort(key=lambda x: (x["km_offset_m"], x["occ_code"]))
    out_path = out_dir / "stage4_candidates.json"
    out_path.write_text(
        json.dumps(
            {
                "inspection_name": manifest["inspection_name"],
                "input_detections": len(dets),
                "deduplicated_candidates": len(candidates),
                "candidates": candidates,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[Stage 4 v2] {len(dets)} detecções -> {len(candidates)} candidatas limpas em {out_path}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Estágio 4 v2 — Deduplicação + Evidências Limpas")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--stage3", type=Path, required=True)
    args = parser.parse_args()
    run_stage4(args.manifest, args.stage3)


if __name__ == "__main__":
    main()
