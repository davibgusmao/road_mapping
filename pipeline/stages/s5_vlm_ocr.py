"""
Estágio 5 (v2) — Análise de Cena + Auditoria Visual Limpa de Ocorrências (Qwen3-VL-8B-FP8 + RapidOCR).

Melhorias críticas da v2:
  1) Envia ao VLM `vlm_ctx_path` (apenas contorno fino verde vazado, ZERO pintura sobre o objeto!)
     + `crop_path` 100% original — restaurando fidelidade de cores (placa branca/vermelha R-19,
     defeitos escuros no asfalto).
  2) Prompt calibrado para engenharia rodoviária brasileira (DNIT / CONTRAN):
     - Classifica corretamente `placa_regulamentacao` (R-19 velocidade, circular branca/borda vermelha),
       `placa_advertencia` (losango amarelo A-*), `placa_indicacao` (retangular verde/azul) e `marco_quilometrico`.
     - Reconhece defeitos reais de pavimento (desagregação, remendo deteriorado, panela/buraco, trinca)
       sem confundi-los com reflexos ou faixas pintadas.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.benchmarks.benchmark_vlm import SYSTEM_PROMPT_DNIT, extract_json
from pipeline.stages.s1_ingest_360 import haversine_m


CROP_VERIFY_PROMPT = """Você é um engenheiro auditor rodoviário brasileiro (DNIT 005/2003-TER, LVC DNIT 008/2003-PRO e Manuais do CONTRAN).
Você receberá DUAS imagens de uma detecção candidata:
  - Imagem 1: vista completa da rodovia com um retângulo fino VERDE marcando apenas a posição da candidata (a imagem interna NÃO foi alterada).
  - Imagem 2: recorte ampliado (crop) 100% original da região destacada.

Audite com precisão se dentro da caixa há uma ocorrência viária REAL:

1. QUANDO RETORNAR "is_real_occurrence": true:
   - PAVIMENTO: panela/buraco, desagregação/esfarelamento do asfalto, remendo asfáltico escuro ou irregular, trinca longitudinal/transversal ou couro de jacaré, afundamento de trilha de roda. (Atenção: remendos/desagregações escuros com borda irregular no asfalto SÃO defeitos reais — NÃO descarte como reflexo!)
   - SINALIZAÇÃO VERTICAL (CONTRAN):
     * placa_regulamentacao (ex.: R-19 limite de velocidade circular fundo branco e borda vermelha, R-1 PARE, proibição de ultrapassar);
     * placa_advertencia (losango amarelo A-*);
     * placa_indicacao (retangular verde/azul/marrom com nomes de locais, distâncias, serviços, ônibus, hotel, saídas);
     * marco_quilometrico (placa pequena de KM);
     * placa_ilegivel (USE ESTA CLASSE quando for CLARAMENTE uma placa rodoviária, mas não for possível ler o texto/símbolo nem identificar com certeza o tipo — por exemplo: placa desbotada, muito distante, borrada pela chuva, obstruída por vegetação ou vista de costas). NUNCA rejeite uma placa real apenas por estar ilegível: marque "is_real_occurrence": true, "category_dnit": "placa_ilegivel", "sign_condition": "ilegivel", "ocr_text": null, "severity": "medium".
   - SEGURANÇA IMEDIATA: objeto físico real caído na pista ou acostamento (pneu, galho, peça, entulho, animal).
   - DRENAGEM / DEFENSA: defensa metálica danificada ou meio-fio quebrado.

2. QUANDO RETORNAR "is_real_occurrence": false:
   - Gota de chuva borrada na lente da câmera;
   - Puro reflexo brilhante de céu/nuvem no asfalto molhado liso (sem borda física ou textura de dano);
   - Veículo normal circulando na pista (carro, van, caminhão);
   - Árvore, arbusto, nuvem, poste vazio sem placa ou faixa de pintura normal intacta.

Responda APENAS com JSON válido seguindo exatamente estas chaves:
{
  "is_real_occurrence": boolean,
  "rejection_reason": string | null,
  "category_group": "pavimento" | "sinalizacao_vertical" | "drenagem" | "acostamento" | "seguranca_imediata",
  "category_dnit": "panela" | "trinca_isolada" | "trinca_jacare" | "remendo" | "afundamento_trilha_roda" | "desgaste" | "placa_regulamentacao" | "placa_advertencia" | "placa_indicacao" | "marco_quilometrico" | "placa_ilegivel" | "defensa_metalica" | "meio_fio" | "objeto_caido",
  "subcategory_code": string | null,
  "severity": "low" | "medium" | "high" | "critical",
  "ocr_text": string | null,
  "sign_condition": "integra" | "desbotada" | "danificada" | "torta" | "obstruida_vegetacao" | "ilegivel" | null,
  "description_pt": string
}"""


def encode_b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def run_rapidocr_on_signs(candidates: list[dict[str, Any]]) -> None:
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return
    sign_cands = [c for c in candidates if c["category_group"] == "sinalizacao_vertical"]
    if not sign_cands:
        return
    print(f"[Stage 5 v2] RapidOCR (PP-OCRv4) em {len(sign_cands)} crops de placas...")
    ocr = RapidOCR()
    for c in sign_cands:
        crop_path = c.get("crop_path")
        if not crop_path or not Path(crop_path).exists():
            c["rapidocr_text"] = None
            continue
        res, _ = ocr(Path(crop_path).read_bytes())
        if res:
            lines = []
            for item in res:
                if item[2] < 0.50:
                    continue
                # Mantém apenas caracteres latinos/portugueses/números (elimina lixo CJK em placas borradas)
                cleaned = re.sub(r"[^A-Za-zÀ-ÿ0-9.,/\- ]+", "", item[1]).strip()
                if len(cleaned) >= 2:
                    lines.append(cleaned)
            c["rapidocr_text"] = " | ".join(lines) if lines else None
        else:
            c["rapidocr_text"] = None


async def call_vlm_json(
    client: httpx.AsyncClient,
    model_name: str,
    system_prompt: str,
    user_text: str,
    image_paths: list[Path],
    sem: asyncio.Semaphore,
    max_tokens: int = 900,
) -> tuple[dict[str, Any] | None, float, str | None]:
    content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
    for p in image_paths:
        if p.exists():
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{encode_b64(p)}"},
                }
            )
    async with sem:
        t0 = time.perf_counter()
        resp = await client.post(
            "/v1/chat/completions",
            json={
                "model": model_name,
                "temperature": 0.1,
                "max_tokens": max_tokens,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": content},
                ],
            },
        )
        elapsed = round(time.perf_counter() - t0, 2)
        resp.raise_for_status()
        raw_text = resp.json()["choices"][0]["message"]["content"]
        parsed, err = extract_json(raw_text)
        return parsed, elapsed, err


async def run_vlm_stage_async(
    manifest: dict[str, Any],
    candidates: list[dict[str, Any]],
    base_url: str,
    model_name: str,
    concurrency: int = 3,
    reuse_frame_analyses: dict[int, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sem = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=concurrency + 4, max_keepalive_connections=concurrency + 2)

    async with httpx.AsyncClient(base_url=base_url, timeout=180.0, limits=limits) as client:
        frames = manifest["frames"]
        if reuse_frame_analyses and len(reuse_frame_analyses) == len(frames):
            print(f"[Stage 5A] Reaproveitando {len(frames)} análises de cena já válidas.")
            frame_results = [reuse_frame_analyses[fr["seq_index"]] for fr in frames]
        else:
            print(f"[Stage 5A] Analisando {len(frames)} frames completos com {model_name}...")

            async def analyze_frame(fr: dict[str, Any]) -> dict[str, Any]:
                view_map = {v["view_type"]: Path(v["image_path"]) for v in fr["views"]}
                imgs = [view_map[k] for k in ("front", "right") if k in view_map]
                prompt = (
                    f"Ponto {fr['filename']} | KM relativo: {fr['km_offset_m'] / 1000:.3f} km | "
                    f"Velocidade: {fr['speed_kmh']} km/h. "
                    "Vistas anexadas: front (pista à frente), right (acostamento direito e placas). "
                    "Produza a análise técnica DNIT/TCU em JSON."
                )
                parsed, elapsed, err = await call_vlm_json(
                    client, model_name, SYSTEM_PROMPT_DNIT, prompt, imgs, sem, max_tokens=900
                )
                return {
                    "seq_index": fr["seq_index"],
                    "filename": fr["filename"],
                    "km_offset_m": fr["km_offset_m"],
                    "latency_sec": elapsed,
                    "json_valid": parsed is not None,
                    "error": err,
                    "analysis": parsed,
                }

            frame_results = list(await asyncio.gather(*(analyze_frame(fr) for fr in frames)))

        print(f"[Stage 5B] Auditando {len(candidates)} ocorrências candidatas (imagens LIMPAS sem máscara pintada)...")

        async def verify_candidate(cand: dict[str, Any]) -> dict[str, Any]:
            ctx_img = Path(cand.get("vlm_ctx_path") or cand["annotated_path"])
            crop_img = Path(cand["crop_path"])
            ocr_hint = cand.get("rapidocr_text")
            prompt = (
                f"Candidata {cand['occ_code']} | Detector: {cand.get('detector')} | "
                f"Sugestão: {cand['category_dnit']} ({cand['category_group']}, score={cand['confidence']:.2f}) | "
                f"Vista: {cand['best_view_type']} | Distância estimada: {cand['distance_m']} m | "
                f"Dimensão estimada: {cand['est_width_m']:.2f}m x {cand['est_length_m']:.2f}m "
                f"(área ~{cand['est_area_m2']:.2f} m²)."
            )
            if ocr_hint:
                prompt += f"\nPista RapidOCR no recorte: \"{ocr_hint}\"."
            prompt += "\nAudite visualmente as imagens originais (sem alteração de cor) e responda APENAS em JSON."

            parsed, elapsed, err = await call_vlm_json(
                client, model_name, CROP_VERIFY_PROMPT, prompt, [ctx_img, crop_img], sem, max_tokens=500
            )

            # Se o best-shot foi rejeitado OU retornou placa ilegível sem OCR, testa o backup_shot
            # (ex.: placa vista de frente na câmera traseira quando a câmera frontal só via as costas!)
            backup = cand.get("backup_shot")
            need_backup = backup is not None and (
                parsed is None
                or parsed.get("is_real_occurrence") is not True
                or (
                    cand["category_group"] == "sinalizacao_vertical"
                    and not parsed.get("ocr_text")
                )
            )
            if need_backup and backup:
                b_ctx = Path(backup["vlm_ctx_path"])
                b_crop = Path(backup["crop_path"])
                b_prompt = (
                    f"Candidata {cand['occ_code']} (vista alternativa {backup['view_type']} / {backup['frame_filename']}) | "
                    f"Distância estimada: {backup['distance_m']} m | Área ~{backup['est_area_m2']:.2f} m².\n"
                    "Audite visualmente as imagens originais e responda APENAS em JSON."
                )
                b_parsed, b_elapsed, b_err = await call_vlm_json(
                    client, model_name, CROP_VERIFY_PROMPT, b_prompt, [b_ctx, b_crop], sem, max_tokens=500
                )
                elapsed = round(elapsed + b_elapsed, 2)
                # Promove o backup se o primário foi rejeitado e o backup confirmou,
                # OU se ambos confirmaram mas o backup leu OCR / melhor condição!
                primary_ok = parsed is not None and parsed.get("is_real_occurrence") is True
                backup_ok = b_parsed is not None and b_parsed.get("is_real_occurrence") is True
                if backup_ok and (
                    not primary_ok
                    or (b_parsed.get("ocr_text") and not (parsed or {}).get("ocr_text"))
                ):
                    cand = {
                        **cand,
                        "best_frame_seq": backup["frame_seq"],
                        "best_frame_filename": backup["frame_filename"],
                        "best_view_type": backup["view_type"],
                        "bbox_norm": backup["bbox_norm"],
                        "distance_m": backup["distance_m"],
                        "est_width_m": backup["est_width_m"],
                        "est_length_m": backup["est_length_m"],
                        "est_area_m2": backup["est_area_m2"],
                        "crop_path": backup["crop_path"],
                        "annotated_path": backup["annotated_path"],
                        "vlm_ctx_path": backup["vlm_ctx_path"],
                    }
                    parsed, err = b_parsed, b_err

            return {
                **cand,
                "vlm_latency_sec": elapsed,
                "vlm_valid": parsed is not None,
                "vlm_error": err,
                "vlm_verdict": parsed,
            }

        verified_results = list(await asyncio.gather(*(verify_candidate(c) for c in candidates)))
        kept = [
            r for r in verified_results
            if r["vlm_valid"] and r["vlm_verdict"].get("is_real_occurrence") is True
        ]
        print(
            f"[Stage 5B] Auditoria concluída: {len(kept)}/{len(candidates)} ocorrências confirmadas "
            f"({len(candidates) - len(kept)} descartadas)."
        )
        return frame_results, verified_results


def run_stage5(
    manifest_path: Path,
    stage4_path: Path,
    base_url: str = "http://127.0.0.1:8001",
    model_name: str = "Qwen/Qwen3-VL-8B-Instruct-FP8",
    concurrency: int = 3,
    reuse_frames: bool = True,
) -> Path:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    s4 = json.loads(stage4_path.read_text(encoding="utf-8"))
    candidates = s4["candidates"]

    prev_s5_path = manifest_path.parent / "stage5_vlm_ocr.json"
    reuse_map = None
    if reuse_frames and prev_s5_path.exists():
        prev = json.loads(prev_s5_path.read_text(encoding="utf-8"))
        valid_prev = {fa["seq_index"]: fa for fa in prev.get("frame_analyses", []) if fa.get("json_valid")}
        if len(valid_prev) == len(manifest["frames"]):
            reuse_map = valid_prev

    run_rapidocr_on_signs(candidates)

    t0 = time.perf_counter()
    frame_results, verified_candidates = asyncio.run(
        run_vlm_stage_async(
            manifest=manifest,
            candidates=candidates,
            base_url=base_url,
            model_name=model_name,
            concurrency=concurrency,
            reuse_frame_analyses=reuse_map,
        )
    )
    total_sec = round(time.perf_counter() - t0, 1)

    confirmed = []
    rejected = []
    for item in verified_candidates:
        v = item.get("vlm_verdict") or {}
        if item.get("vlm_valid") and v.get("is_real_occurrence") is True:
            cat_group = v.get("category_group") or item["category_group"]
            cat_dnit = v.get("category_dnit") or item["category_dnit"]
            area_m2 = float(item.get("est_area_m2") or 0.0)
            dist_m = float(item.get("distance_m") or 0.0)

            # Sanidade geométrica pós-VLM:
            # 1) Não permite reclassificar caixa gigante de chão (> 8 m²) como placa
            if cat_group == "sinalizacao_vertical" and area_m2 > 8.0:
                rejected.append({"occ_code": item["occ_code"], "raw_category": item["category_dnit"], "frame": item["best_frame_filename"], "view": item["best_view_type"], "reason": f"area_incompativel_placa ({area_m2:.1f}m2)"})
                continue
            # 2) Objetos caídos além de 25m não são auditáveis com segurança
            if cat_group == "seguranca_imediata" and dist_m > 25.0:
                rejected.append({"occ_code": item["occ_code"], "raw_category": item["category_dnit"], "frame": item["best_frame_filename"], "view": item["best_view_type"], "reason": f"objeto_distante_demais ({dist_m:.1f}m)"})
                continue

            merged_ocr = v.get("ocr_text") or item.get("rapidocr_text")
            confirmed.append(
                {
                    "occ_code": item["occ_code"],
                    "category_group": cat_group,
                    "category_dnit": cat_dnit,
                    "subcategory_code": v.get("subcategory_code"),
                    "severity": v.get("severity") or "medium",
                    "confidence": item["confidence"],
                    "best_frame_seq": item["best_frame_seq"],
                    "best_frame_filename": item["best_frame_filename"],
                    "best_view_type": item["best_view_type"],
                    "bbox_norm": item["bbox_norm"],
                    "proj_lat": item["proj_lat"],
                    "proj_lon": item["proj_lon"],
                    "road_side": item.get("road_side"),
                    "km_offset_m": item["km_offset_m"],
                    "distance_m": item["distance_m"],
                    "est_width_m": item["est_width_m"],
                    "est_length_m": item["est_length_m"],
                    "est_area_m2": item["est_area_m2"],
                    "ocr_text": merged_ocr,
                    "sign_condition": v.get("sign_condition"),
                    "description_pt": v.get("description_pt") or "",
                    "crop_path": item["crop_path"],
                    "annotated_path": item["annotated_path"],
                    "evidence_frames": item["evidence_frames"],
                    "verified_by_vlm": True,
                }
            )
        else:
            rejected.append(
                {
                    "occ_code": item["occ_code"],
                    "raw_category": item["category_dnit"],
                    "detector": item.get("detector"),
                    "frame": item["best_frame_filename"],
                    "view": item["best_view_type"],
                    "reason": v.get("rejection_reason") or item.get("vlm_error") or "rejected",
                }
            )

    # Deduplicação final pós-VLM:
    # Prioriza placas legíveis (com OCR) e mais próximas (menor distance_m), fundindo ecos distantes
    # do mesmo lado da via (front -> lateral -> rear) em uma única placa física no mapa!
    def _ocr_tokens(val: str | None) -> set[str]:
        if not val:
            return set()
        return {t for t in re.findall(r"[a-z0-9]+", val.lower()) if len(t) >= 2}

    confirmed.sort(
        key=lambda x: (
            0 if x.get("ocr_text") else 1,
            float(x.get("distance_m") or 999.0),
        )
    )
    dedup_final: list[dict[str, Any]] = []
    for cand in confirmed:
        is_dup = False
        c_toks = _ocr_tokens(cand.get("ocr_text"))
        c_dist = float(cand.get("distance_m") or 20.0)
        for kept in dedup_final:
            if cand["category_group"] != kept["category_group"]:
                continue
            d_geo = haversine_m(cand["proj_lat"], cand["proj_lon"], kept["proj_lat"], kept["proj_lon"])
            d_km = abs(cand["km_offset_m"] - kept["km_offset_m"])
            if cand["category_group"] == "sinalizacao_vertical":
                same_side = (not cand.get("road_side")) or (not kept.get("road_side")) or (cand["road_side"] == kept["road_side"])
                if not same_side:
                    continue
                k_toks = _ocr_tokens(kept.get("ocr_text"))
                k_dist = float(kept.get("distance_m") or 20.0)
                ocr_overlap = bool(c_toks and k_toks and (c_toks & k_toks))
                adaptive_rad = min(38.0, max(18.0, 0.55 * max(c_dist, k_dist)))
                # Funde se: mesmo texto OCR em até 90m, OU mesmo lado dentro do raio adaptativo à distância
                if (ocr_overlap and d_km <= 90.0) or (d_geo <= adaptive_rad):
                    is_dup = True
            elif d_geo <= 14.0:
                is_dup = True
            if is_dup:
                kept["evidence_frames"] = kept.get("evidence_frames", []) + cand.get("evidence_frames", [])
                break
        if not is_dup:
            dedup_final.append(cand)
    dedup_final.sort(key=lambda x: (x["km_offset_m"], x["occ_code"]))
    confirmed = dedup_final

    out_path = manifest_path.parent / "stage5_vlm_ocr.json"
    out_path.write_text(
        json.dumps(
            {
                "inspection_name": manifest["inspection_name"],
                "vlm_model": model_name,
                "elapsed_sec": total_sec,
                "frames_analyzed": len(frame_results),
                "occurrences_confirmed": len(confirmed),
                "occurrences_rejected": len(rejected),
                "frame_analyses": frame_results,
                "confirmed_occurrences": confirmed,
                "rejected_candidates": rejected,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"[Stage 5 v2] Finalizado em {total_sec}s -> {len(confirmed)} confirmadas, "
        f"{len(rejected)} descartadas. Salvo em {out_path}"
    )
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Estágio 5 v2 — VLM Limpo + RapidOCR")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--stage4", type=Path, required=True)
    parser.add_argument("--base-url", type=str, default="http://127.0.0.1:8001")
    parser.add_argument("--model", type=str, default="Qwen/Qwen3-VL-8B-Instruct-FP8")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--force-frames", action="store_true")
    args = parser.parse_args()
    run_stage5(args.manifest, args.stage4, args.base_url, args.model, args.concurrency, reuse_frames=not args.force_frames)


if __name__ == "__main__":
    main()
