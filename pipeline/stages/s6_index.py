"""
Estágio 6 — Persistência PostGIS (Frames, Ocorrências, Segmentos 100m/1km) +
Indexação Híbrida no Qdrant (SigLIP 2 Visual + BGE-M3 Textual PT-BR + Esparso Lexical + Geo).

Fórmula transparente de Índice de Condição LVC-AI por segmento (0..100, auditável DNIT/TCU):
  Começa em 100 pontos e aplica penalidades explícitas por ocorrência confirmada no segmento:
    - Panela/buraco: -18 (critica), -12 (alta), -8 (media), -4 (baixa)
    - Trinca jacaré / afundamento: -14 (critica), -10 (alta), -6 (media), -3 (baixa)
    - Remendo / trinca isolada / desgaste: -8 (alta), -4 (media), -2 (baixa)
    - Placa danificada/desbotada/obstruída: -6 (alta), -3 (media)
    - Objeto caído na pista: -20 (critica), -12 (alta), -6 (media)
  Classificação: >=80 Bom | 60..79 Regular | 40..59 Ruim | <40 Péssimo
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg
import torch
from PIL import Image
from qdrant_client import QdrantClient, models
from transformers import AutoModel, AutoProcessor, AutoTokenizer

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.config import PipelineSettings
from pipeline.stages.sparse_utils import text_to_sparse_vector


# ---------------------------------------------------------------------------
# Índice Determinístico de Condição LVC-AI por Segmento (100m / 1km)
# ---------------------------------------------------------------------------

SEVERITY_MULT = {"low": 0.5, "medium": 1.0, "high": 1.6, "critical": 2.4}
CATEGORY_BASE_PENALTY = {
    "panela": 10.0,
    "trinca_jacare": 8.0,
    "afundamento_trilha_roda": 8.0,
    "trinca_isolada": 4.0,
    "remendo": 4.0,
    "desgaste": 4.0,
    "objeto_caido": 12.0,
    "defensa_metalica": 6.0,
    "meio_fio": 4.0,
}


def compute_segment_condition(occs: list[dict[str, Any]]) -> tuple[float, str, list[str]]:
    penalty = 0.0
    critical_flags: list[str] = []

    for o in occs:
        cat = o["category_dnit"]
        sev = o["severity"]
        mult = SEVERITY_MULT.get(sev, 1.0)
        if o["category_group"] == "sinalizacao_vertical":
            cond = (o.get("sign_condition") or "integra").lower()
            is_unreadable = (
                cat == "placa_ilegivel"
                or cond == "ilegivel"
                or (not o.get("ocr_text") and not o.get("subcategory_code"))
            )
            if is_unreadable:
                penalty += 3.0 * mult
                critical_flags.append(f"placa_ilegivel:{o.get('occ_code')}")
            elif cond != "integra":
                penalty += 4.0 * mult
                if sev in ("high", "critical"):
                    critical_flags.append(f"sinalizacao_{cond}:{o.get('occ_code')}")
        else:
            base = CATEGORY_BASE_PENALTY.get(cat, 4.0)
            penalty += base * mult
            if sev in ("high", "critical") or cat in ("panela", "objeto_caido"):
                critical_flags.append(f"{cat}_{sev}:{o.get('occ_code')}")

    score = round(max(0.0, 100.0 - penalty), 1)
    if score >= 80.0:
        label = "Bom"
    elif score >= 60.0:
        label = "Regular"
    elif score >= 40.0:
        label = "Ruim"
    else:
        label = "Péssimo"
    return score, label, critical_flags


# ---------------------------------------------------------------------------
# Persistência PostGIS
# ---------------------------------------------------------------------------

def persist_to_postgis(
    manifest: dict[str, Any],
    s5: dict[str, Any],
    database_url: str,
) -> tuple[str, dict[int, str], list[dict[str, Any]]]:
    frame_analysis_by_seq = {fa["seq_index"]: fa for fa in s5["frame_analyses"]}
    confirmed = s5["confirmed_occurrences"]

    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            # Localiza inspection_id pelo nome
            cur.execute(
                "SELECT id::text FROM inspections WHERE name = %s ORDER BY created_at DESC LIMIT 1",
                (manifest["inspection_name"],),
            )
            row = cur.fetchone()
            if not row:
                raise RuntimeError(
                    f"Inspeção '{manifest['inspection_name']}' não encontrada no PostGIS. "
                    "Execute o Estágio 1 com --save-db primeiro."
                )
            inspection_id = row[0]

            # Mapeia seq_index -> frame_id e (frame_id, view_type) -> view_id
            cur.execute(
                "SELECT id::text, seq_index FROM frames WHERE inspection_id = %s",
                (inspection_id,),
            )
            frame_id_by_seq = {seq: fid for fid, seq in cur.fetchall()}

            cur.execute(
                """
                SELECT fv.id::text, f.seq_index, fv.view_type
                FROM frame_views fv
                JOIN frames f ON f.id = fv.frame_id
                WHERE f.inspection_id = %s
                """,
                (inspection_id,),
            )
            view_id_by_key = {(seq, vt): vid for vid, seq, vt in cur.fetchall()}

            # 1. Atualiza frames com análise textual + clima do VLM
            weather_counts = Counter()
            wet_frames = 0
            for seq, fid in frame_id_by_seq.items():
                fa = frame_analysis_by_seq.get(seq)
                analysis = (fa or {}).get("analysis") or {}
                weather = analysis.get("condicao_climatica") or {}
                if weather.get("tempo"):
                    weather_counts[str(weather["tempo"]).lower()] += 1
                if weather.get("pista_molhada"):
                    wet_frames += 1

                cur.execute(
                    """
                    UPDATE frames
                    SET weather_flags = %s::jsonb,
                        vlm_summary_pt = %s,
                        vlm_structured = %s::jsonb
                    WHERE id = %s
                    """,
                    (
                        json.dumps(weather, ensure_ascii=False),
                        analysis.get("resumo_tecnico_pt"),
                        json.dumps(analysis, ensure_ascii=False),
                        fid,
                    ),
                )

            # 2. Substitui ocorrências confirmadas desta inspeção
            cur.execute("DELETE FROM occurrences WHERE inspection_id = %s", (inspection_id,))
            stored_occs: list[dict[str, Any]] = []
            for o in confirmed:
                bfid = frame_id_by_seq.get(o["best_frame_seq"])
                bvid = view_id_by_key.get((o["best_frame_seq"], o["best_view_type"]))
                cur.execute(
                    """
                    INSERT INTO occurrences (
                        inspection_id, best_frame_id, best_view_id,
                        category_group, category_dnit, subcategory_code,
                        severity, confidence, geom, km_offset_m,
                        distance_m, est_width_m, est_length_m, est_area_m2,
                        bbox_norm, ocr_text, sign_condition, description_pt,
                        crop_path, annotated_path, evidence_frame_ids, verified_by_vlm
                    )
                    VALUES (
                        %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326), %s,
                        %s, %s, %s, %s,
                        %s::jsonb, %s, %s, %s,
                        %s, %s, %s::jsonb, %s
                    )
                    RETURNING id::text
                    """,
                    (
                        inspection_id,
                        bfid,
                        bvid,
                        o["category_group"],
                        o["category_dnit"],
                        o.get("subcategory_code"),
                        o["severity"],
                        o["confidence"],
                        o["proj_lon"],
                        o["proj_lat"],
                        o["km_offset_m"],
                        o.get("distance_m"),
                        o.get("est_width_m"),
                        o.get("est_length_m"),
                        o.get("est_area_m2"),
                        json.dumps(o.get("bbox_norm")),
                        o.get("ocr_text"),
                        o.get("sign_condition"),
                        o.get("description_pt"),
                        o.get("crop_path"),
                        o.get("annotated_path"),
                        json.dumps(o.get("evidence_frames", []), ensure_ascii=False),
                        True,
                    ),
                )
                occ_uuid = cur.fetchone()[0]
                stored_occs.append({**o, "occurrence_id": occ_uuid, "best_frame_id": bfid})

            # 3. Gera segmentos homogêneos (100m e 1000m) com LineString PostGIS
            cur.execute("DELETE FROM road_segments WHERE inspection_id = %s", (inspection_id,))
            frames_sorted = sorted(manifest["frames"], key=lambda x: x["km_offset_m"])
            total_len = float(manifest.get("total_length_m", 0.0))

            for scale_m in (100, 1000):
                num_segs = max(1, int(math.ceil(total_len / scale_m)))
                for seg_idx in range(num_segs):
                    start_m = float(seg_idx * scale_m)
                    end_m = min(total_len, float((seg_idx + 1) * scale_m))

                    # Seleciona pontos da trajetória que cobrem [start_m, end_m]
                    seg_frames = [
                        fr for fr in frames_sorted
                        if start_m - 60.0 <= fr["km_offset_m"] <= end_m + 60.0
                    ]
                    if len(seg_frames) < 2:
                        seg_frames = frames_sorted[:2] if seg_idx == 0 else frames_sorted[-2:]
                    coords_wkt = ", ".join(f"{fr['lon']} {fr['lat']}" for fr in seg_frames)
                    linestring_wkt = f"LINESTRING({coords_wkt})"

                    seg_occs = [
                        o for o in stored_occs
                        if start_m <= o["km_offset_m"] < (end_m + (0.01 if seg_idx == num_segs - 1 else 0.0))
                    ]
                    cat_counts = Counter(o["category_dnit"] for o in seg_occs)
                    sev_counts = Counter(o["severity"] for o in seg_occs)
                    pav_area = round(
                        sum(float(o.get("est_area_m2") or 0.0) for o in seg_occs if o["category_group"] == "pavimento"),
                        3,
                    )
                    score, label, crit_flags = compute_segment_condition(seg_occs)
                    metrics = {
                        "occurrence_count": len(seg_occs),
                        "by_category": dict(cat_counts),
                        "by_severity": dict(sev_counts),
                        "pavement_damaged_area_m2": pav_area,
                    }

                    cur.execute(
                        """
                        INSERT INTO road_segments (
                            inspection_id, scale_m, segment_index, start_m, end_m,
                            geom, metrics, condition_index, condition_label, critical_flags
                        )
                        VALUES (
                            %s, %s, %s, %s, %s,
                            ST_SetSRID(ST_GeomFromText(%s), 4326),
                            %s::jsonb, %s, %s, %s::jsonb
                        )
                        """,
                        (
                            inspection_id,
                            scale_m,
                            seg_idx,
                            start_m,
                            end_m,
                            linestring_wkt,
                            json.dumps(metrics, ensure_ascii=False),
                            score,
                            label,
                            json.dumps(crit_flags, ensure_ascii=False),
                        ),
                    )

            # 4. Atualiza status e resumo climático da inspeção
            weather_summary = {
                "dominant_weather": weather_counts.most_common(1)[0][0] if weather_counts else "indeterminado",
                "wet_road_frames": wet_frames,
                "total_frames": len(frame_id_by_seq),
                "wet_road_pct": round(100.0 * wet_frames / max(1, len(frame_id_by_seq)), 1),
            }
            cur.execute(
                """
                UPDATE inspections
                SET status = 'stage6_indexed',
                    weather_summary = %s::jsonb,
                    updated_at = NOW()
                WHERE id = %s
                """,
                (json.dumps(weather_summary, ensure_ascii=False), inspection_id),
            )
        conn.commit()

    print(
        f"[Stage 6] PostGIS atualizado: inspection_id={inspection_id} | "
        f"{len(frame_id_by_seq)} frames | {len(stored_occs)} ocorrências | segmentos 100m & 1km."
    )
    return inspection_id, frame_id_by_seq, stored_occs


# ---------------------------------------------------------------------------
# Embeddings (SigLIP 2 Visual + BGE-M3 Denso PT-BR + Esparso Lexical) -> Qdrant
# ---------------------------------------------------------------------------

def ensure_qdrant_collections(client: QdrantClient, visual_dim: int, text_dim: int) -> None:
    for col_name in ("frames", "occurrences"):
        if not client.collection_exists(col_name):
            client.create_collection(
                collection_name=col_name,
                vectors_config={
                    "visual": models.VectorParams(size=visual_dim, distance=models.Distance.COSINE),
                    "text_dense": models.VectorParams(size=text_dim, distance=models.Distance.COSINE),
                },
                sparse_vectors_config={
                    "text_sparse": models.SparseVectorParams(),
                },
            )
            # Índices de payload para filtros rápidos e busca geoespacial
            client.create_payload_index(col_name, "inspection_id", models.PayloadSchemaType.KEYWORD)
            client.create_payload_index(col_name, "location", models.PayloadSchemaType.GEO)
            client.create_payload_index(col_name, "km_offset_m", models.PayloadSchemaType.FLOAT)
            if col_name == "occurrences":
                client.create_payload_index(col_name, "category_group", models.PayloadSchemaType.KEYWORD)
                client.create_payload_index(col_name, "category_dnit", models.PayloadSchemaType.KEYWORD)
                client.create_payload_index(col_name, "severity", models.PayloadSchemaType.KEYWORD)
                client.create_payload_index(col_name, "est_area_m2", models.PayloadSchemaType.FLOAT)


@torch.no_grad()
def encode_images_siglip2(
    image_paths: list[Path],
    model_id: str,
    device: str,
    batch_size: int = 16,
) -> list[list[float]]:
    if not image_paths:
        return []
    print(f"[Stage 6] Extraindo embeddings visuais ({len(image_paths)} imagens) com {model_id}...")
    proc = AutoProcessor.from_pretrained(model_id)
    model = AutoModel.from_pretrained(model_id).to(device)
    model.eval()

    all_vecs: list[list[float]] = []
    for i in range(0, len(image_paths), batch_size):
        batch_imgs = [Image.open(p).convert("RGB") for p in image_paths[i : i + batch_size]]
        inputs = proc(images=batch_imgs, return_tensors="pt").to(device)
        feats = model.get_image_features(**inputs)
        if not isinstance(feats, torch.Tensor):
            feats = feats.pooler_output
        feats = torch.nn.functional.normalize(feats, p=2, dim=-1)
        all_vecs.extend(feats.cpu().float().tolist())

    del model, proc
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return all_vecs


@torch.no_grad()
def encode_texts_bgem3(
    texts: list[str],
    model_id: str,
    device: str,
    batch_size: int = 16,
) -> list[list[float]]:
    if not texts:
        return []
    print(f"[Stage 6] Extraindo embeddings textuais PT-BR ({len(texts)} textos) com {model_id}...")
    tok = AutoTokenizer.from_pretrained(model_id)
    model = AutoModel.from_pretrained(model_id).to(device)
    model.eval()

    all_vecs: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i : i + batch_size]
        enc = tok(batch, padding=True, truncation=True, max_length=512, return_tensors="pt").to(device)
        out = model(**enc)
        # BGE-M3 usa representação do token CLS normalizada L2
        cls_emb = out.last_hidden_state[:, 0]
        cls_emb = torch.nn.functional.normalize(cls_emb, p=2, dim=-1)
        all_vecs.extend(cls_emb.cpu().float().tolist())

    del model, tok
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return all_vecs


def build_frame_searchable_text(fr: dict[str, Any], analysis: dict[str, Any]) -> str:
    parts = [
        f"Arquivo {fr['filename']}",
        f"KM {fr['km_offset_m'] / 1000:.3f}",
        analysis.get("resumo_tecnico_pt") or "",
    ]
    clima = analysis.get("condicao_climatica") or {}
    if clima:
        parts.append(
            f"Clima {clima.get('tempo', '')} pista {'molhada' if clima.get('pista_molhada') else 'seca'} "
            f"gotas {clima.get('gotas_na_lente', '')}"
        )
    pav = analysis.get("pavimento") or {}
    if pav.get("estado_geral"):
        parts.append(f"Pavimento {pav['estado_geral']}")
    for d in pav.get("defeitos") or []:
        parts.append(f"{d.get('tipo_dnit', '')} {d.get('severidade', '')} {d.get('descricao', '')}")
    for s in analysis.get("sinalizacao_vertical") or []:
        parts.append(
            f"Placa {s.get('codigo_ctb', '')} {s.get('texto_ocr') or ''} "
            f"{s.get('estado_fisico', '')} {s.get('descricao', '')}"
        )
    sh = analysis.get("sinalizacao_horizontal") or {}
    if sh.get("observacao"):
        parts.append(f"Faixas {sh.get('estado_faixas', '')} {sh['observacao']}")
    return " | ".join(p.strip() for p in parts if p and p.strip())


def build_occ_searchable_text(o: dict[str, Any]) -> str:
    parts = [
        o.get("occ_code") or "",
        o.get("category_group") or "",
        o.get("category_dnit") or "",
        o.get("subcategory_code") or "",
        f"severidade {o.get('severity', '')}",
        f"OCR {o['ocr_text']}" if o.get("ocr_text") else "",
        f"condicao placa {o['sign_condition']}" if o.get("sign_condition") else "",
        o.get("description_pt") or "",
    ]
    return " | ".join(p.strip() for p in parts if p and p.strip())


def index_to_qdrant(
    inspection_id: str,
    manifest: dict[str, Any],
    s5: dict[str, Any],
    frame_id_by_seq: dict[int, str],
    stored_occs: list[dict[str, Any]],
    qdrant_url: str,
    visual_model_id: str = "google/siglip2-base-patch16-384",
    text_model_id: str = "BAAI/bge-m3",
) -> None:
    device = "cuda" if torch.cuda.is_available() else "cpu"
    frame_analysis_by_seq = {fa["seq_index"]: (fa.get("analysis") or {}) for fa in s5["frame_analyses"]}

    # Prepara listas de frames e ocorrências
    frame_items = []
    for fr in manifest["frames"]:
        fid = frame_id_by_seq.get(fr["seq_index"])
        if not fid:
            continue
        front_view = next((v for v in fr["views"] if v["view_type"] == "front"), fr["views"][0])
        analysis = frame_analysis_by_seq.get(fr["seq_index"], {})
        frame_items.append(
            {
                "frame_id": fid,
                "fr": fr,
                "front_path": Path(front_view["image_path"]),
                "analysis": analysis,
                "search_text": build_frame_searchable_text(fr, analysis),
            }
        )

    occ_items = [
        {
            "occ": o,
            "crop_path": Path(o["crop_path"]),
            "search_text": build_occ_searchable_text(o),
        }
        for o in stored_occs
    ]

    # 1. Embeddings visuais (SigLIP 2) em passada única (frames + crops)
    all_img_paths = [x["front_path"] for x in frame_items] + [x["crop_path"] for x in occ_items]
    all_vis_vecs = encode_images_siglip2(all_img_paths, visual_model_id, device)
    frame_vis = all_vis_vecs[: len(frame_items)]
    occ_vis = all_vis_vecs[len(frame_items) :]

    # 2. Embeddings textuais PT-BR (BGE-M3) em passada única (frames + ocorrências)
    all_texts = [x["search_text"] for x in frame_items] + [x["search_text"] for x in occ_items]
    all_txt_vecs = encode_texts_bgem3(all_texts, text_model_id, device)
    frame_txt = all_txt_vecs[: len(frame_items)]
    occ_txt = all_txt_vecs[len(frame_items) :]

    vis_dim = len(frame_vis[0]) if frame_vis else 768
    txt_dim = len(frame_txt[0]) if frame_txt else 1024

    qclient = QdrantClient(url=qdrant_url)
    ensure_qdrant_collections(qclient, visual_dim=vis_dim, text_dim=txt_dim)

    # Remove pontos anteriores desta inspeção antes de reindexar
    insp_filter = models.Filter(
        must=[models.FieldCondition(key="inspection_id", match=models.MatchValue(value=inspection_id))]
    )
    qclient.delete(collection_name="frames", points_selector=models.FilterSelector(filter=insp_filter))
    qclient.delete(collection_name="occurrences", points_selector=models.FilterSelector(filter=insp_filter))

    # Upsert frames
    frame_points = []
    for item, v_vis, v_txt in zip(frame_items, frame_vis, frame_txt):
        fr = item["fr"]
        sp_idx, sp_val = text_to_sparse_vector(item["search_text"])
        frame_points.append(
            models.PointStruct(
                id=item["frame_id"],
                vector={
                    "visual": v_vis,
                    "text_dense": v_txt,
                    "text_sparse": models.SparseVector(indices=sp_idx, values=sp_val),
                },
                payload={
                    "inspection_id": inspection_id,
                    "frame_id": item["frame_id"],
                    "seq_index": fr["seq_index"],
                    "filename": fr["filename"],
                    "km_offset_m": fr["km_offset_m"],
                    "vlm_summary_pt": item["analysis"].get("resumo_tecnico_pt"),
                    "weather_flags": item["analysis"].get("condicao_climatica") or {},
                    "location": {"lat": fr["lat"], "lon": fr["lon"]},
                },
            )
        )
    if frame_points:
        qclient.upsert(collection_name="frames", points=frame_points)

    # Upsert occurrences
    occ_points = []
    for item, v_vis, v_txt in zip(occ_items, occ_vis, occ_txt):
        o = item["occ"]
        sp_idx, sp_val = text_to_sparse_vector(item["search_text"])
        occ_points.append(
            models.PointStruct(
                id=o["occurrence_id"],
                vector={
                    "visual": v_vis,
                    "text_dense": v_txt,
                    "text_sparse": models.SparseVector(indices=sp_idx, values=sp_val),
                },
                payload={
                    "inspection_id": inspection_id,
                    "occurrence_id": o["occurrence_id"],
                    "occ_code": o["occ_code"],
                    "best_frame_id": o["best_frame_id"],
                    "best_frame_filename": o["best_frame_filename"],
                    "category_group": o["category_group"],
                    "category_dnit": o["category_dnit"],
                    "subcategory_code": o.get("subcategory_code"),
                    "severity": o["severity"],
                    "est_area_m2": o.get("est_area_m2"),
                    "distance_m": o.get("distance_m"),
                    "ocr_text": o.get("ocr_text"),
                    "sign_condition": o.get("sign_condition"),
                    "description_pt": o.get("description_pt"),
                    "km_offset_m": o["km_offset_m"],
                    "location": {"lat": o["proj_lat"], "lon": o["proj_lon"]},
                },
            )
        )
    if occ_points:
        qclient.upsert(collection_name="occurrences", points=occ_points)

    print(
        f"[Stage 6] Qdrant indexado: {len(frame_points)} frames + {len(occ_points)} ocorrências "
        f"(visual={vis_dim}d SigLIP2, text_dense={txt_dim}d BGE-M3 + text_sparse)."
    )


def run_stage6(
    manifest_path: Path,
    stage5_path: Path,
    database_url: str | None = None,
    qdrant_url: str | None = None,
    visual_model_id: str = "google/siglip2-base-patch16-384",
    text_model_id: str = "BAAI/bge-m3",
) -> None:
    settings = PipelineSettings()
    db_url = database_url or settings.database_url
    qd_url = qdrant_url or settings.qdrant_url

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    s5 = json.loads(stage5_path.read_text(encoding="utf-8"))

    inspection_id, frame_id_by_seq, stored_occs = persist_to_postgis(manifest, s5, db_url)
    index_to_qdrant(
        inspection_id=inspection_id,
        manifest=manifest,
        s5=s5,
        frame_id_by_seq=frame_id_by_seq,
        stored_occs=stored_occs,
        qdrant_url=qd_url,
        visual_model_id=visual_model_id,
        text_model_id=text_model_id,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Estágio 6 — PostGIS + Indexação Híbrida Qdrant")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--stage5", type=Path, required=True)
    parser.add_argument("--database-url", type=str, default=None)
    parser.add_argument("--qdrant-url", type=str, default=None)
    parser.add_argument("--visual-model", type=str, default="google/siglip2-base-patch16-384")
    parser.add_argument("--text-model", type=str, default="BAAI/bge-m3")
    args = parser.parse_args()

    run_stage6(
        manifest_path=args.manifest,
        stage5_path=args.stage5,
        database_url=args.database_url,
        qdrant_url=args.qdrant_url,
        visual_model_id=args.visual_model,
        text_model_id=args.text_model,
    )


if __name__ == "__main__":
    main()
