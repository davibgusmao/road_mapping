"""
Estágio 2 (v2) — Detecção Híbrida Especializada + Tiling de Alta Resolução + SAM.

Combina 4 especialistas complementares rodando sequencialmente na RTX 4070 Ti SUPER:
  1) Pavimento RDD2022 (`dronefreak/rdd2022-yolov8m`): trincas D00/D10/D20, panelas D40
     em frame completo + recorte ampliado da faixa de rolamento inferior.
  2) Segmentação de Panelas/Desagregação (`keremberke/yolov8m-pothole-segmentation`):
     máscaras justas de panelas, remendos degradados e desagregação do asfalto.
  3) Sinalização Vertical (`dsilbermann/traffic_sign_detection_europe` + `cvtechniques/TrafficSignDetection`):
     caixas justas APENAS na chapa da placa (sem o poste!), rodando em frame completo +
     3 tiles sobrepostos na faixa do horizonte (zoom 2x) para pegar placas pequenas a 25-45 m.
  4) Open-Vocabulary (`IDEA-Research/grounding-dino-base`): focado em objetos caídos na pista
     (pneus, galhos, cargas, obstáculos) e defensas metálicas danificadas.
  5) SAM (`facebook/sam-vit-base`): gera máscaras de pixels precisas para todas as detecções
     sem máscara prévia, aplicando filtro morfológico anti-poste nas placas.
"""

from __future__ import annotations

import argparse
import gc
import json
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import torch
from huggingface_hub import hf_hub_download
from PIL import Image
from transformers import (
    AutoModelForZeroShotObjectDetection,
    AutoProcessor,
    SamModel,
    SamProcessor,
)
from ultralytics import YOLO

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.config import cv_imread, cv_imwrite


# ---------------------------------------------------------------------------
# Utilitários geométricos e mapeamento DNIT
# ---------------------------------------------------------------------------

def box_iou(a: list[float], b: list[float]) -> float:
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def map_rdd_class(cls_name: str) -> tuple[str, str]:
    c = cls_name.upper().strip()
    if "D40" in c or "POTHOLE" in c:
        return "pavimento", "panela"
    if "D20" in c or "ALLIGATOR" in c:
        return "pavimento", "trinca_jacare"
    if "D00" in c or "D10" in c or "CRACK" in c:
        return "pavimento", "trinca_isolada"
    if "PATCH" in c or "REPAIR" in c:
        return "pavimento", "remendo"
    return "pavimento", "desgaste"


def strip_pole_from_sign_mask(mask_bool: np.ndarray, bbox_px: list[float]) -> tuple[np.ndarray, list[float]]:
    """
    Remove eventual resquício de poste vertical abaixo da chapa da placa na máscara SAM:
    encontra a largura máxima horizontal da placa e descarta linhas inferiores com largura < 38%
    da largura máxima (perfil típico de haste/poste metálico).
    """
    ys, xs = np.where(mask_bool)
    if ys.size < 16:
        return mask_bool, bbox_px

    y_min, y_max = int(ys.min()), int(ys.max())
    row_widths: list[tuple[int, int]] = []
    for y in range(y_min, y_max + 1):
        row_xs = np.where(mask_bool[y])[0]
        w = int(row_xs.max() - row_xs.min() + 1) if row_xs.size else 0
        row_widths.append((y, w))

    max_w = max((w for _, w in row_widths), default=0)
    if max_w < 8:
        return mask_bool, bbox_px

    # Encontra o y do pico de largura (centro da chapa) e corta abaixo onde vira haste fina
    peak_y = max(row_widths, key=lambda t: t[1])[0]
    cut_y = y_max
    thin_run = 0
    for y, w in row_widths:
        if y <= peak_y:
            continue
        if w < max_w * 0.38:
            thin_run += 1
            if thin_run >= 4:
                cut_y = y - thin_run
                break
        else:
            thin_run = 0

    cleaned = mask_bool.copy()
    if cut_y < y_max:
        cleaned[cut_y + 1 :, :] = False

    cys, cxs = np.where(cleaned)
    if cys.size >= 12:
        new_box = [float(cxs.min()), float(cys.min()), float(cxs.max() + 1), float(cys.max() + 1)]
        return cleaned, new_box
    return mask_bool, bbox_px


def run_yolo_on_rois(
    model: YOLO,
    img_bgr: np.ndarray,
    rois: list[tuple[int, int, int, int]],
    conf: float,
    imgsz: int = 960,
) -> list[dict[str, Any]]:
    """Executa YOLO sobre lista de ROIs (x0, y0, x1, y1) projetando caixas/máscaras para o frame completo."""
    h_full, w_full = img_bgr.shape[:2]
    results_out: list[dict[str, Any]] = []

    for x0, y0, x1, y1 in rois:
        crop = img_bgr[y0:y1, x0:x1]
        if crop.size == 0:
            continue
        preds = model.predict(crop, conf=conf, imgsz=imgsz, verbose=False, device=0 if torch.cuda.is_available() else "cpu")
        if not preds:
            continue
        res = preds[0]
        names = res.names or {}
        has_masks = res.masks is not None and res.masks.data is not None

        for idx_b, box in enumerate(res.boxes):
            bx1, by1, bx2, by2 = [float(v) for v in box.xyxy[0].cpu().tolist()]
            gx1 = max(0.0, min(float(w_full - 1), bx1 + x0))
            gy1 = max(0.0, min(float(h_full - 1), by1 + y0))
            gx2 = max(gx1 + 1.0, min(float(w_full), bx2 + x0))
            gy2 = max(gy1 + 1.0, min(float(h_full), by2 + y0))
            cls_id = int(box.cls[0].item())
            score = float(box.conf[0].item())
            cls_name = str(names.get(cls_id, cls_id))

            mask_full = None
            if has_masks:
                m_small = res.masks.data[idx_b].cpu().numpy()
                m_crop = cv2.resize(m_small, (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR) > 0.5
                mask_full = np.zeros((h_full, w_full), dtype=bool)
                mask_full[y0:y1, x0:x1] = m_crop

            results_out.append(
                {
                    "raw_label": cls_name,
                    "score": round(score, 4),
                    "bbox_px": [round(gx1, 1), round(gy1, 1), round(gx2, 1), round(gy2, 1)],
                    "mask_bool": mask_full,
                }
            )
    return results_out


def filter_and_nms_v2(
    dets: list[dict[str, Any]],
    img_w: int,
    img_h: int,
    iou_thresh: float = 0.42,
) -> list[dict[str, Any]]:
    valid: list[dict[str, Any]] = []
    img_area = float(img_w * img_h)

    for d in dets:
        x1, y1, x2, y2 = d["bbox_px"]
        bw, bh = x2 - x1, y2 - y1
        area = bw * bh
        cy_norm = ((y1 + y2) * 0.5) / img_h
        group = d["category_group"]

        if group == "sinalizacao_vertical":
            # Permite placas distantes (>= 10 px) para máximo recall de sinalização vertical
            if bw < 10 or bh < 10 or area / img_area > 0.16:
                continue
            if cy_norm < 0.18 or cy_norm > 0.82:
                continue
            if bw / max(1.0, bh) > 4.5 or bh / max(1.0, bw) > 3.5:
                continue
        elif group == "pavimento":
            # Pavimento fica estritamente abaixo do horizonte (~52% da altura) e sem caixas gigantes
            if bw < 18 or bh < 14 or area / img_area > 0.22:
                continue
            if cy_norm < 0.52:
                continue
        else:
            # Objetos caídos na pista precisam estar próximos o suficiente para auditoria real (y > 54%)
            if bw < 18 or bh < 18 or area / img_area > 0.12:
                continue
            if cy_norm < 0.54:
                continue

        d["bbox_norm"] = [
            round(x1 / img_w, 4),
            round(y1 / img_h, 4),
            round(x2 / img_w, 4),
            round(y2 / img_h, 4),
        ]
        valid.append(d)

    valid.sort(key=lambda x: x["score"], reverse=True)
    kept: list[dict[str, Any]] = []
    for cand in valid:
        if any(
            cand["category_group"] == k["category_group"]
            and box_iou(cand["bbox_px"], k["bbox_px"]) > iou_thresh
            for k in kept
        ):
            continue
        kept.append(cand)
    return kept


def run_stage2(manifest_path: Path, views_filter: list[str] | None = None) -> Path:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    out_dir = manifest_path.parent
    masks_dir = out_dir / "masks"
    masks_dir.mkdir(parents=True, exist_ok=True)

    active_views = set(views_filter or ["front", "right", "side_right", "rear", "side_left", "left"])
    device = "cuda" if torch.cuda.is_available() else "cpu"

    # Estrutura acumuladora por (frame_seq, view_type)
    view_entries: list[dict[str, Any]] = []
    for fr in manifest["frames"]:
        for vw in fr["views"]:
            vtype = vw["view_type"]
            if vtype not in active_views:
                continue
            vpath = Path(vw["image_path"])
            if not vpath.exists():
                continue
            view_entries.append(
                {
                    "frame_seq": fr["seq_index"],
                    "frame_filename": fr["filename"],
                    "view_type": vtype,
                    "view_path": str(vpath),
                    "width_px": vw["width_px"],
                    "height_px": vw["height_px"],
                    "raw_dets": [],
                }
            )

    # ------------------------------------------------------------------
    # 1) ESPECIALISTA PAVIMENTO: RDD2022 YOLOv8m + Pothole-Seg YOLOv8m
    # ------------------------------------------------------------------
    print("[Stage 2.1] Baixando/carregando especialistas de PAVIMENTO (RDD2022 + Pothole-Seg)...")
    rdd_w = hf_hub_download("dronefreak/rdd2022-yolov8m", "best.pt")
    pot_w = hf_hub_download("keremberke/yolov8m-pothole-segmentation", "best.pt")
    rdd_model = YOLO(rdd_w)
    pot_model = YOLO(pot_w)

    pav_count = 0
    for ve in view_entries:
        if ve["view_type"] not in ("front", "rear", "left"):
            continue
        img_bgr = cv_imread(ve["view_path"], cv2.IMREAD_COLOR)
        if img_bgr is None:
            continue
        h, w = img_bgr.shape[:2]
        # ROI 1: imagem inteira | ROI 2: pista inferior em zoom (y: 45%-100%, x: 0%-100%)
        rois_pav = [
            (0, 0, w, h),
            (0, int(h * 0.45), int(w * 0.65), h),
            (int(w * 0.35), int(h * 0.45), w, h),
        ]

        for r in run_yolo_on_rois(rdd_model, img_bgr, rois_pav, conf=0.22, imgsz=960):
            grp, cat = map_rdd_class(r["raw_label"])
            ve["raw_dets"].append({**r, "category_group": grp, "category_dnit": cat, "detector": "rdd2022_yolov8m"})
            pav_count += 1

        for r in run_yolo_on_rois(pot_model, img_bgr, rois_pav, conf=0.25, imgsz=960):
            ve["raw_dets"].append(
                {**r, "category_group": "pavimento", "category_dnit": "panela", "detector": "pothole_seg_yolov8m"}
            )
            pav_count += 1

    print(f"[Stage 2.1] Pavimento concluído: {pav_count} candidatos brutos.")
    del rdd_model, pot_model
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    # ------------------------------------------------------------------
    # 2) ESPECIALISTA PLACAS: Europe/Vienna + TrafficSignDetection + Horizon Tiling 2x
    # ------------------------------------------------------------------
    print("[Stage 2.2] Baixando/carregando especialistas de PLACAS + Tiling de horizonte...")
    sign1_w = hf_hub_download("dsilbermann/traffic_sign_detection_europe", "model.pt")
    sign2_w = hf_hub_download("cvtechniques/TrafficSignDetection", "best.pt")
    sign1_model = YOLO(sign1_w)
    sign2_model = YOLO(sign2_w)

    sign_count = 0
    for ve in view_entries:
        img_bgr = cv_imread(ve["view_path"], cv2.IMREAD_COLOR)
        if img_bgr is None:
            continue
        h, w = img_bgr.shape[:2]
        # Imagem inteira + 4 tiles sobrepostos na faixa do horizonte (zoom 2.5x) em TODAS as 6 vistas!
        y0, y1 = int(h * 0.18), int(h * 0.74)
        rois_sign = [
            (0, 0, w, h),
            (0, y0, int(w * 0.34), y1),
            (int(w * 0.22), y0, int(w * 0.56), y1),
            (int(w * 0.44), y0, int(w * 0.78), y1),
            (int(w * 0.66), y0, w, y1),
        ]

        for r in run_yolo_on_rois(sign1_model, img_bgr, rois_sign, conf=0.14, imgsz=960):
            ve["raw_dets"].append(
                {**r, "category_group": "sinalizacao_vertical", "category_dnit": "placa_sinalizacao", "detector": "yolo_sign_eu"}
            )
            sign_count += 1

        for r in run_yolo_on_rois(sign2_model, img_bgr, rois_sign, conf=0.18, imgsz=960):
            ve["raw_dets"].append(
                {**r, "category_group": "sinalizacao_vertical", "category_dnit": "placa_sinalizacao", "detector": "yolo_sign_v2"}
            )
            sign_count += 1

    print(f"[Stage 2.2] Placas concluído: {sign_count} candidatos brutos.")
    del sign1_model, sign2_model
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    # ------------------------------------------------------------------
    # 3) OPEN-VOCAB (Grounding DINO): TODAS as 6 vistas para placas (inclusive de costas/azuis/verdes/km) + objetos caídos
    # ------------------------------------------------------------------
    print("[Stage 2.3] Rodando Grounding DINO em todas as 6 vistas para placas (max-recall) e objetos caídos...")
    dino_id = "IDEA-Research/grounding-dino-base"
    dino_proc = AutoProcessor.from_pretrained(dino_id)
    dino_model = AutoModelForZeroShotObjectDetection.from_pretrained(dino_id).to(device)
    dino_model.eval()

    for ve in view_entries:
        img = Image.open(ve["view_path"]).convert("RGB")

        # Passada A: Placas de sinalização em TODAS as 6 vistas (pega placas verdes/azuis, de costas e marcos KM)
        sign_prompt = "traffic sign . road sign . highway sign . speed limit sign . blue road sign . green road sign . kilometer marker ."
        inputs_s = dino_proc(images=img, text=sign_prompt, return_tensors="pt").to(device)
        with torch.no_grad():
            outputs_s = dino_model(**inputs_s)
        target_sizes = torch.tensor([[img.height, img.width]], device=device)
        res_s = dino_proc.post_process_grounded_object_detection(
            outputs_s, inputs_s.input_ids, threshold=0.22, text_threshold=0.20, target_sizes=target_sizes
        )[0]
        labels_s = res_s.get("text_labels", res_s.get("labels", []))
        for box, score, label in zip(res_s["boxes"].cpu().tolist(), res_s["scores"].cpu().tolist(), labels_s):
            ve["raw_dets"].append(
                {
                    "raw_label": str(label).lower(),
                    "category_group": "sinalizacao_vertical",
                    "category_dnit": "placa_sinalizacao",
                    "score": round(float(score), 4),
                    "bbox_px": [round(float(v), 1) for v in box],
                    "mask_bool": None,
                    "detector": "grounding_dino_sign",
                }
            )

        # Passada B: Objetos caídos na pista (front/rear) e defensas (right/left)
        if ve["view_type"] in ("front", "rear"):
            obj_prompt = "fallen tire . fallen debris . obstacle on road ."
            inputs_o = dino_proc(images=img, text=obj_prompt, return_tensors="pt").to(device)
            with torch.no_grad():
                outputs_o = dino_model(**inputs_o)
            res_o = dino_proc.post_process_grounded_object_detection(
                outputs_o, inputs_o.input_ids, threshold=0.30, text_threshold=0.27, target_sizes=target_sizes
            )[0]
            labels_o = res_o.get("text_labels", res_o.get("labels", []))
            for box, score, label in zip(res_o["boxes"].cpu().tolist(), res_o["scores"].cpu().tolist(), labels_o):
                ve["raw_dets"].append(
                    {
                        "raw_label": str(label).lower(),
                        "category_group": "seguranca_imediata",
                        "category_dnit": "objeto_caido",
                        "score": round(float(score), 4),
                        "bbox_px": [round(float(v), 1) for v in box],
                        "mask_bool": None,
                        "detector": "grounding_dino_obj",
                    }
                )

    del dino_model, dino_proc
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    # ------------------------------------------------------------------
    # 4) Filtragem + NMS + SAM (somente onde ainda não há máscara) + Strip Pole nas Placas
    # ------------------------------------------------------------------
    for ve in view_entries:
        ve["detections"] = filter_and_nms_v2(ve["raw_dets"], ve["width_px"], ve["height_px"])
        del ve["raw_dets"]

    views_needing_sam = [
        ve for ve in view_entries
        if any(d.get("mask_bool") is None for d in ve["detections"])
    ]
    if views_needing_sam:
        sam_id = "facebook/sam-vit-base"
        print(f"[Stage 2.4] Refinando máscaras com {sam_id} em {len(views_needing_sam)} vistas...")
        sam_proc = SamProcessor.from_pretrained(sam_id)
        sam_model = SamModel.from_pretrained(sam_id).to(device)
        sam_model.eval()

        for ve in views_needing_sam:
            need_idx = [i for i, d in enumerate(ve["detections"]) if d.get("mask_bool") is None]
            if not need_idx:
                continue
            img = Image.open(ve["view_path"]).convert("RGB")
            boxes = [ve["detections"][i]["bbox_px"] for i in need_idx]
            inputs = sam_proc(img, input_boxes=[boxes], return_tensors="pt").to(device)
            with torch.no_grad():
                outputs = sam_model(**inputs)
            masks = sam_proc.image_processor.post_process_masks(
                outputs.pred_masks.cpu(),
                inputs["original_sizes"].cpu(),
                inputs["reshaped_input_sizes"].cpu(),
            )[0]
            iou_scores = outputs.iou_scores[0].cpu()
            for k, det_i in enumerate(need_idx):
                best_k = int(torch.argmax(iou_scores[k]).item())
                ve["detections"][det_i]["mask_bool"] = masks[k, best_k].numpy().astype(bool)
                ve["detections"][det_i]["sam_iou"] = round(float(iou_scores[k, best_k].item()), 4)

        del sam_model, sam_proc
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    # Salva máscaras e finaliza metadados (removendo poste das placas!)
    total_dets = 0
    summary_by_cat: dict[str, int] = {}
    for ve in view_entries:
        w, h = ve["width_px"], ve["height_px"]
        for idx_d, d in enumerate(ve["detections"]):
            det_id = f"{Path(ve['frame_filename']).stem}_{ve['view_type']}_{idx_d:02d}"
            d["det_id"] = det_id
            d["frame_seq"] = ve["frame_seq"]
            d["frame_filename"] = ve["frame_filename"]
            d["view_type"] = ve["view_type"]
            d["view_path"] = ve["view_path"]

            mask_bool = d.pop("mask_bool", None)
            if mask_bool is not None:
                if d["category_group"] == "sinalizacao_vertical":
                    mask_bool, new_box = strip_pole_from_sign_mask(mask_bool, d["bbox_px"])
                    d["bbox_px"] = [round(v, 1) for v in new_box]
                    d["bbox_norm"] = [
                        round(new_box[0] / w, 4),
                        round(new_box[1] / h, 4),
                        round(new_box[2] / w, 4),
                        round(new_box[3] / h, 4),
                    ]
                d["mask_area_px"] = int(mask_bool.sum())
                mpath = masks_dir / f"{det_id}.png"
                cv_imwrite(mpath, (mask_bool.astype(np.uint8) * 255))
                d["mask_path"] = str(mpath.resolve())
            else:
                d["mask_area_px"] = None
                d["mask_path"] = None

            k = f"{d['category_group']}:{d['category_dnit']}"
            summary_by_cat[k] = summary_by_cat.get(k, 0) + 1
            total_dets += 1

    out_path = out_dir / "stage2_detections.json"
    payload = {
        "inspection_name": manifest["inspection_name"],
        "detectors": [
            "dronefreak/rdd2022-yolov8m",
            "keremberke/yolov8m-pothole-segmentation",
            "dsilbermann/traffic_sign_detection_europe",
            "cvtechniques/TrafficSignDetection",
            "IDEA-Research/grounding-dino-base",
            "facebook/sam-vit-base",
        ],
        "total_detections": total_dets,
        "summary_by_category": summary_by_cat,
        "views": view_entries,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[Stage 2 v2] Concluído: {total_dets} candidatos em {len(view_entries)} vistas | Resumo: {summary_by_cat}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Estágio 2 v2 — Especialistas Pavimento/Placas + SAM")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--views", type=str, default="front,right,side_right,rear,side_left,left")
    args = parser.parse_args()
    run_stage2(args.manifest, [v.strip() for v in args.views.split(",") if v.strip()])


if __name__ == "__main__":
    main()
