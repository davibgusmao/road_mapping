"""
Estágio 7 (v2 — Padrão Institucional DNIT / TCU)
Agregação Determinística (ICM-AI / LVC DNIT 008/2003-PRO / Resolução DNIT nº 5/2022) +
4 Gráficos Analíticos 220 DPI + Matriz de Achados TCU + Parecer LLM + PDF Editorial + GIS.

Estrutura institucional:
  - Capa formal + Ficha Técnica + Hash SHA-256 da cadeia de evidências
  - Cabeçalho e rodapé correntes (Página X de Y) via @page CSS
  - 1. Sumário Executivo e Indicadores (ICM-AI, IP 70%, IC 30%, ICPF 0-5, IES A-E)
  - 2. Metodologia LVC-AI / ICM-AI e Ressalvas Técnicas (Clima / Óptica)
  - 3. Análise Gráfica: Perfil Longitudinal, Mapa Temático GPS, Distribuição DNIT, Classes/Sinalização
  - 4. Matriz de Achados de Auditoria (Padrão NAT/TCU: Achado, Critério, Evidências, Risco, Encaminhamento)
  - 5. Parecer Técnico Consolidado (LLM ancorada exclusivamente nos dados determinísticos)
  - Anexos A (Segmentos 100 m), B (Inventário de Sinalização CONTRAN), C (Pavimento/Segurança), D (Caderno Fotográfico)
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import html
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
import psycopg

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.config import PipelineSettings


LLM_REPORT_SYSTEM_PROMPT = """Você é um Auditor Federal de Controle Externo / Engenheiro Rodoviário Sênior redigindo o Parecer Técnico Consolidado de um Relatório de Inspeção Viária (LVC-AI / ICM-AI) para o DNIT e o Tribunal de Contas da União (TCU).

REGRAS ESTRITAS DE RIGOR E ANTI-ALUCINAÇÃO:
1. Use EXCLUSIVAMENTE os números, índices (ICM-AI, IP, IC, ICPF, IES), códigos de ocorrência (OCC-xxxx), marcos quilométricos, áreas e textos OCR presentes no JSON fornecido. NUNCA invente números ou fatos.
2. Escreva em português formal, impessoal e objetivo, típico de relatórios de auditoria da SeinfraRodovia/TCU e da CGMRR/DNIT.
3. Deixe explícita a ressalva metodológica: o levantamento óptico automatizado por câmera 360° produz índices estimativos (LVC-AI / ICM-AI) de alta rastreabilidade fotográfica, devendo subsidiar a priorização de campo e não substituir ensaios normativos com treliça/perfilômetro (DNIT 006/2003-PRO). Mencione também as condições climáticas registradas (percentual de pista molhada e gotas na lente).
4. Estruture a resposta em Markdown limpo (sem bloco ```markdown) com EXATAMENTE estas 5 seções numeradas:
   ## 1. Diagnóstico Executivo do Trecho Inspecionado
   ## 2. Avaliação Funcional do Pavimento (IP) e Conservação (IC / ICM-AI)
   ## 3. Análise da Sinalização Vertical e Horizontal (CONTRAN / DNIT)
   ## 4. Riscos Imediatos à Segurança Viária e Condições da Coleta
   ## 5. Encaminhamentos e Recomendações Priorizadas ao Gestor
5. Cite explicitamente os códigos reais das ocorrências (ex.: OCC-0005, OCC-0023, OCC-0047, OCC-0052) sempre em quilômetros (ex.: km 0,58 — nunca em metros) e respeitando rigorosamente o campo `classe_dnit` de cada ocorrência (não confunda `placa_indicacao` com `placa_regulamentacao`)."""


# ---------------------------------------------------------------------------
# Classificações Oficiais DNIT (Res. nº 5/2022 ICM & Norma 008/2003-PRO LVC)
# ---------------------------------------------------------------------------

def is_unreadable_sign(o: dict[str, Any]) -> bool:
    if o["category_group"] != "sinalizacao_vertical":
        return False
    cond = (o.get("sign_condition") or "").lower()
    ocr = (o.get("ocr_text") or "").strip()
    has_ocr = bool(ocr) and (ocr.lower() != "null")
    if has_ocr:
        return False
    return o["category_dnit"] == "placa_ilegivel" or cond in ("ilegivel", "obstruida_vegetacao") or (not o.get("subcategory_code"))


def compute_dnit_indices(occs: list[dict[str, Any]], length_m: float) -> dict[str, Any]:
    """
    Calcula indicadores estimativos alinhados à Resolução DNIT nº 5/2022 (ICM) e DNIT 008/2003-PRO (LVC):
      - IP (Índice de Pavimentação, 0..100, peso 70%): penaliza panelas, trincas, remendos, desgaste e área degradada.
      - IC (Índice de Conservação, 0..100, peso 30%): penaliza placas ilegíveis/obstruídas/danificadas, drenagem/defensa e objetos na pista.
      - ICM_AI = 0.70 * IP + 0.30 * IC
      - ICPF_est (0.0..5.0) e IES_code (A..E) conforme DNIT 008/2003-PRO.
    """
    sev_w = {"low": 0.6, "medium": 1.0, "high": 1.6, "critical": 2.4}
    pav_pen = 0.0
    cons_pen = 0.0
    pav_area = 0.0

    for o in occs:
        grp = o["category_group"]
        cat = o["category_dnit"]
        w = sev_w.get(o.get("severity") or "medium", 1.0)
        if grp == "pavimento":
            base = {"panela": 16.0, "trinca_jacare": 12.0, "afundamento_trilha_roda": 12.0, "trinca_isolada": 6.5, "remendo": 5.0, "desgaste": 5.0}.get(cat, 6.0)
            area = float(o.get("est_area_m2") or 0.0)
            pav_area += area
            pav_pen += base * w + min(10.0, area * 1.5)
        elif grp == "sinalizacao_vertical":
            if is_unreadable_sign(o):
                cons_pen += 7.0
            elif (o.get("sign_condition") or "integra").lower() != "integra":
                cons_pen += 9.0
        elif grp == "seguranca_imediata":
            cons_pen += 14.0 * w
        else:
            cons_pen += 8.0 * w

    # Normalização suave por extensão (trechos de 100 m = fator 1.0; trecho total escala pela densidade por 100 m)
    scale_factor = max(1.0, length_m / 100.0)
    ip = round(max(0.0, 100.0 - pav_pen / math.sqrt(scale_factor)), 1)
    ic = round(max(0.0, 100.0 - cons_pen / math.sqrt(scale_factor)), 1)
    icm = round(0.70 * ip + 0.30 * ic, 1)

    icpf = round((ip / 100.0) * 5.0, 2)
    if icm >= 85.0:
        concept, ies_code, intervention = "Ótimo", "A", "Conservação rotineira"
    elif icm >= 70.0:
        concept, ies_code, intervention = "Bom", "B", "Conservação rotineira / selagem pontual"
    elif icm >= 50.0:
        concept, ies_code, intervention = "Regular", "C", "Correções localizadas / manutenção de sinalização"
    elif icm >= 30.0:
        concept, ies_code, intervention = "Ruim", "D", "Recapeamento com correções prévias"
    else:
        concept, ies_code, intervention = "Péssimo", "E", "Restauração / intervenção emergencial"

    return {
        "ip_score": ip,
        "ic_score": ic,
        "icm_score": icm,
        "icpf_est": icpf,
        "ies_code": ies_code,
        "concept": concept,
        "intervention": intervention,
        "pav_area_m2": round(pav_area, 3),
    }


def build_tcu_audit_findings(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Gera a Matriz de Achados de Auditoria determinística no padrão NAT/TCU."""
    occs = data["occurrences"]
    pav_occs = [o for o in occs if o["category_group"] == "pavimento"]
    unreadable_signs = [o for o in occs if is_unreadable_sign(o)]
    safety_occs = [o for o in occs if o["category_group"] == "seguranca_imediata"]
    ws = data["inspection"].get("weather_summary") or {}

    findings: list[dict[str, Any]] = []

    if pav_occs:
        codes = ", ".join(f"{o['occ_code']} (km {o['km_offset_m']/1000:.2f})" for o in pav_occs)
        tot_area = sum(float(o.get("est_area_m2") or 0.0) for o in pav_occs)
        findings.append(
            {
                "id": "A1",
                "title": "Patologias superficiais no pavimento asfáltico (trincas / desagregação)",
                "criteria": "Norma DNIT 005/2003-TER (Defeitos em Pavimentos Flexíveis); DNIT 008/2003-PRO (LVC); Resolução DNIT nº 5/2022 (IP/ICM).",
                "evidence": f"{len(pav_occs)} ocorrências auditadas totalizando {tot_area:.2f} m² estimados: {codes}.",
                "risk": "Evolução de trincas para panelas por infiltração de água pluvial, elevando custo de restauração e risco de aquaplanagem/perda de controle.",
                "action": "Executar selagem de trincas e reparo localizado (tapa-buraco/remendo superficial) com prioridade de curto prazo nos pontos georreferenciados.",
                "priority": "Média / Curto Prazo",
            }
        )

    if unreadable_signs:
        codes = ", ".join(f"{o['occ_code']} (km {o['km_offset_m']/1000:.2f})" for o in unreadable_signs[:8])
        more = f" (+{len(unreadable_signs) - 8} outras)" if len(unreadable_signs) > 8 else ""
        findings.append(
            {
                "id": "A2",
                "title": "Sinalização vertical ilegível, sem identificação óptica ou obstruída por vegetação",
                "criteria": "Código de Trânsito Brasileiro (Lei 9.503/1997, art. 80 e 90); Manuais Brasileiros de Sinalização de Trânsito (CONTRAN); Programa BR-Legal / DNIT.",
                "evidence": f"{len(unreadable_signs)} placas sinalizadas com alerta (?) por ilegibilidade, distância/ângulo ou obstrução vegetal: {codes}{more}.",
                "risk": "Comprometimento da legibilidade e retrorrefletividade da sinalização, reduzindo tempo de reação do condutor sob chuva/período noturno.",
                "action": "Realizar roçada da faixa de domínio junto às placas obstruídas e vistoria de retrorrefletividade/substituição das chapas degradadas.",
                "priority": "Média / Curto Prazo",
            }
        )

    if safety_occs:
        codes = ", ".join(f"{o['occ_code']} (km {o['km_offset_m']/1000:.2f})" for o in safety_occs)
        findings.append(
            {
                "id": "A3",
                "title": "Presença de objetos ou obstáculos na faixa de rolamento / acostamento",
                "criteria": "Manual de Conservação Rodoviária do DNIT (IPR-710); art. 1º §3º e art. 90 do CTB (segurança viária e desobstrução da via).",
                "evidence": f"{len(safety_occs)} registros georreferenciados em faixa de rolamento ou bordo do acostamento: {codes}.",
                "risk": "Risco imediato de colisão, desvio brusco de trajetória ou dano a pneumáticos/veículos em velocidade rodoviária (~80 km/h).",
                "action": "Acionar equipe de conservação rotineira / inspeção de tráfego para varredura e remoção imediata dos obstáculos nos pontos indicados.",
                "priority": "Alta / Imediata",
            }
        )

    wet_pct = float(ws.get("wet_road_pct") or 0.0)
    if wet_pct >= 30.0:
        findings.append(
            {
                "id": "R1",
                "title": "Ressalva Técnica de Coleta — Condição climática adversa (pista molhada e gotas na lente)",
                "criteria": "Boas práticas de LVC informatizado (Resolução DNIT nº 5/2022) e Normas de Auditoria do TCU (limitações de escopo e evidência).",
                "evidence": f"{wet_pct:.1f}% dos frames capturados sob pista molhada ({ws.get('dominant_weather', 'nublado')}), com presença pontual de gotas na cúpula 360°.",
                "risk": "Possível subnotificação de microtrincas capilares sob lâmina d'água ou placas muito distantes parcialmente borradas.",
                "action": "Considerar o presente relatório como diagnóstico conservador auditável; para medições contratuais de IGG/flecha, complementar em pista seca.",
                "priority": "Informativa / Ressalva",
            }
        )

    return findings


# ---------------------------------------------------------------------------
# Extração Determinística do PostGIS
# ---------------------------------------------------------------------------

def fetch_deterministic_data(
    database_url: str,
    inspection_name: str | None = None,
    inspection_id: str | None = None,
) -> dict[str, Any]:
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            if inspection_id:
                cur.execute(
                    """
                    SELECT id::text, name, highway_code, captured_at, camera_model,
                           camera_height_m, total_length_m, frame_count, weather_summary, status
                    FROM inspections WHERE id = %s
                    """,
                    (inspection_id,),
                )
            else:
                cur.execute(
                    """
                    SELECT id::text, name, highway_code, captured_at, camera_model,
                           camera_height_m, total_length_m, frame_count, weather_summary, status
                    FROM inspections WHERE name = %s ORDER BY created_at DESC LIMIT 1
                    """,
                    (inspection_name,),
                )
            row = cur.fetchone()
            if not row:
                raise RuntimeError("Inspeção não encontrada no PostGIS.")

            insp = {
                "id": row[0],
                "name": row[1],
                "highway_code": row[2] or "Rodovia Federal",
                "captured_at": row[3].isoformat() if row[3] else None,
                "camera_model": row[4] or "GoPro Max 360°",
                "camera_height_m": row[5] or 1.7,
                "total_length_m": round(float(row[6] or 0.0), 2),
                "frame_count": int(row[7] or 0),
                "weather_summary": row[8] or {},
                "status": row[9],
            }

            cur.execute(
                """
                SELECT id::text, seq_index, filename, ST_Y(geom), ST_X(geom),
                       altitude_m, heading_deg, speed_kmh, km_offset_m,
                       weather_flags, lens_quality_score, vlm_summary_pt
                FROM frames WHERE inspection_id = %s ORDER BY seq_index
                """,
                (insp["id"],),
            )
            frames = [
                {
                    "id": r[0], "seq_index": r[1], "filename": r[2],
                    "lat": round(float(r[3]), 6), "lon": round(float(r[4]), 6),
                    "altitude_m": round(float(r[5]), 1) if r[5] is not None else None,
                    "heading_deg": r[6], "speed_kmh": r[7],
                    "km_offset_m": round(float(r[8]), 2),
                    "weather_flags": r[9] or {}, "lens_quality_score": r[10],
                    "vlm_summary_pt": r[11],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT o.id::text, f.filename, fv.view_type,
                       o.category_group, o.category_dnit, o.subcategory_code,
                       o.severity, o.confidence, ST_Y(o.geom), ST_X(o.geom),
                       o.km_offset_m, o.distance_m, o.est_width_m, o.est_length_m, o.est_area_m2,
                       o.ocr_text, o.sign_condition, o.description_pt,
                       o.crop_path, o.annotated_path, o.evidence_frame_ids
                FROM occurrences o
                LEFT JOIN frames f ON f.id = o.best_frame_id
                LEFT JOIN frame_views fv ON fv.id = o.best_view_id
                WHERE o.inspection_id = %s
                ORDER BY o.km_offset_m, o.severity DESC
                """,
                (insp["id"],),
            )
            occurrences = []
            for idx_o, r in enumerate(cur.fetchall(), start=1):
                occ_code = Path(r[18]).stem.replace("_crop", "").replace("_alt", "") if r[18] else f"OCC-{idx_o:04d}"
                occurrences.append(
                    {
                        "id": r[0],
                        "occ_code": occ_code,
                        "frame_filename": r[1],
                        "view_type": r[2],
                        "category_group": r[3],
                        "category_dnit": r[4],
                        "subcategory_code": r[5],
                        "severity": r[6],
                        "confidence": round(float(r[7] or 0.0), 3),
                        "lat": round(float(r[8]), 6),
                        "lon": round(float(r[9]), 6),
                        "km_offset_m": round(float(r[10] or 0.0), 2),
                        "distance_m": round(float(r[11] or 0.0), 2),
                        "est_width_m": round(float(r[12] or 0.0), 3),
                        "est_length_m": round(float(r[13] or 0.0), 3),
                        "est_area_m2": round(float(r[14] or 0.0), 3),
                        "ocr_text": r[15],
                        "sign_condition": r[16],
                        "description_pt": r[17],
                        "crop_path": r[18],
                        "annotated_path": r[19],
                        "evidence_count": len(r[20] or []),
                    }
                )

            cur.execute(
                """
                SELECT scale_m, segment_index, start_m, end_m,
                       ST_AsGeoJSON(geom), metrics, condition_index, condition_label, critical_flags
                FROM road_segments WHERE inspection_id = %s ORDER BY scale_m, segment_index
                """,
                (insp["id"],),
            )
            segments_100 = []
            segments_1000 = []
            for r in cur.fetchall():
                start_m, end_m = round(float(r[2]), 1), round(float(r[3]), 1)
                seg_occs = [o for o in occurrences if start_m <= o["km_offset_m"] < (end_m + 0.05)]
                dnit_idx = compute_dnit_indices(seg_occs, max(100.0, end_m - start_m))
                seg = {
                    "scale_m": r[0],
                    "segment_index": r[1],
                    "start_m": start_m,
                    "end_m": end_m,
                    "geojson": json.loads(r[4]),
                    "metrics": r[5] or {},
                    "condition_index": dnit_idx["icm_score"],
                    "condition_label": dnit_idx["concept"],
                    "ip_score": dnit_idx["ip_score"],
                    "ic_score": dnit_idx["ic_score"],
                    "icm_score": dnit_idx["icm_score"],
                    "icpf_est": dnit_idx["icpf_est"],
                    "ies_code": dnit_idx["ies_code"],
                    "intervention": dnit_idx["intervention"],
                    "occurrence_count": len(seg_occs),
                    "critical_flags": r[8] or [],
                }
                if r[0] == 100:
                    segments_100.append(seg)
                else:
                    segments_1000.append(seg)

    # Infere referência quilométrica real caso haja Marco Quilométrico detectado (ex.: KM 190)
    km_ref_label = None
    for o in occurrences:
        if o["category_dnit"] == "marco_quilometrico" and o.get("ocr_text"):
            m = re.search(r"\d+", str(o["ocr_text"]))
            if m:
                km_val = float(m.group(0))
                km_start = km_val - (o["km_offset_m"] / 1000.0)
                km_end = km_start + (insp["total_length_m"] / 1000.0)
                km_ref_label = f"KM {km_start:.2f} ao KM {km_end:.2f} (ref. Marco {int(km_val)} — {o['occ_code']})"
                break

    overall_dnit = compute_dnit_indices(occurrences, insp["total_length_m"])
    concept_dist = Counter(s["condition_label"] for s in segments_100)
    by_group = Counter(o["category_group"] for o in occurrences)
    by_cat = Counter(o["category_dnit"] for o in occurrences)
    by_sev = Counter(o["severity"] for o in occurrences)
    signs_all = [o for o in occurrences if o["category_group"] == "sinalizacao_vertical"]
    signs_unreadable = [o for o in signs_all if is_unreadable_sign(o)]
    signs_legible = [o for o in signs_all if not is_unreadable_sign(o)]

    avg_ip = round(sum(s["ip_score"] for s in segments_100) / max(1, len(segments_100)), 1)
    avg_ic = round(sum(s["ic_score"] for s in segments_100) / max(1, len(segments_100)), 1)
    avg_icm = round(sum(s["icm_score"] for s in segments_100) / max(1, len(segments_100)), 1)
    overall_icpf = round((avg_ip / 100.0) * 5.0, 2)
    if avg_icm >= 85.0:
        overall_concept, overall_ies, overall_interv = "Ótimo", "A", "Conservação rotineira"
    elif avg_icm >= 70.0:
        overall_concept, overall_ies, overall_interv = "Bom", "B", "Conservação rotineira / selagem pontual"
    elif avg_icm >= 50.0:
        overall_concept, overall_ies, overall_interv = "Regular", "C", "Correções localizadas / manutenção de sinalização"
    elif avg_icm >= 30.0:
        overall_concept, overall_ies, overall_interv = "Ruim", "D", "Recapeamento com correções prévias"
    else:
        overall_concept, overall_ies, overall_interv = "Péssimo", "E", "Restauração / intervenção emergencial"

    # Hash SHA-256 determinístico da cadeia de evidências (auditabilidade TCU)
    chain_str = json.dumps(
        [(o["occ_code"], o["lat"], o["lon"], o["category_dnit"], o["ocr_text"]) for o in occurrences],
        sort_keys=True,
    )
    evidence_sha256 = hashlib.sha256(chain_str.encode("utf-8")).hexdigest()[:16].upper()

    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "evidence_hash": evidence_sha256,
        "km_ref_label": km_ref_label or f"0,00 km a {insp['total_length_m']/1000:.2f} km (referência relativa)",
        "inspection": insp,
        "kpis": {
            "total_length_km": round(insp["total_length_m"] / 1000.0, 3),
            "total_frames": len(frames),
            "total_occurrences": len(occurrences),
            "by_group": dict(by_group),
            "by_category": dict(by_cat),
            "by_severity": dict(by_sev),
            "avg_ip_100m": avg_ip,
            "avg_ic_100m": avg_ic,
            "avg_icm_100m": avg_icm,
            "avg_condition_index_100m": avg_icm,
            "overall_icpf_est": overall_icpf,
            "overall_ies_code": overall_ies,
            "overall_concept": overall_concept,
            "overall_intervention": overall_interv,
            "pavement_damaged_area_m2": overall_dnit["pav_area_m2"],
            "concept_distribution_100m": dict(concept_dist),
            "segments_100m_count": len(segments_100),
            "segments_1km_count": len(segments_1000),
            "pavement_defects_count": by_group.get("pavimento", 0),
            "vertical_signs_count": len(signs_all),
            "signs_legible_count": len(signs_legible),
            "signs_unreadable_count": len(signs_unreadable),
            "safety_alerts_count": by_group.get("seguranca_imediata", 0),
            "avg_speed_kmh": round(sum(float(f.get("speed_kmh") or 0) for f in frames) / max(1, len(frames)), 1),
        },
        "worst_segments_100m": [
            {k: v for k, v in s.items() if k != "geojson"}
            for s in sorted(segments_100, key=lambda x: x["icm_score"])[:5]
        ],
        "segments_100m": segments_100,
        "segments_1km": segments_1000,
        "occurrences": occurrences,
        "frames": frames,
    }
    data["audit_findings"] = build_tcu_audit_findings(data)
    return data


# ---------------------------------------------------------------------------
# Geração dos 4 Gráficos Analíticos 220 DPI (Estilo Institucional DNIT/TCU)
# ---------------------------------------------------------------------------

def generate_charts(data: dict[str, Any], charts_dir: Path, prefix: str) -> dict[str, Path]:
    charts_dir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "axes.edgecolor": "#cbd5e1",
        "axes.linewidth": 0.8,
        "grid.color": "#e2e8f0",
        "grid.linestyle": "--",
        "grid.alpha": 0.8,
    })

    out_paths: dict[str, Path] = {}
    segs = data["segments_100m"]
    occs = data["occurrences"]
    frames = data["frames"]

    # 1. GRÁFICO 1: Perfil Longitudinal ICM-AI, IP (Pavimento) e IC (Conservação) por 100 m
    fig, ax = plt.subplots(figsize=(8.6, 3.4), dpi=220)
    xs = [(s["start_m"] + s["end_m"]) / 2000.0 for s in segs]
    ys_icm = [s["icm_score"] for s in segs]
    ys_ip = [s["ip_score"] for s in segs]
    ys_ic = [s["ic_score"] for s in segs]

    # Faixas normativas de fundo
    ax.axhspan(85, 102, color="#dcfce7", alpha=0.55, label="Ótimo (≥85)")
    ax.axhspan(70, 85, color="#ecfccb", alpha=0.45, label="Bom (70–84)")
    ax.axhspan(50, 70, color="#fef9c3", alpha=0.55, label="Regular (50–69)")
    ax.axhspan(30, 50, color="#ffedd5", alpha=0.55, label="Ruim (30–49)")
    ax.axhspan(0, 30, color="#fee2e2", alpha=0.55, label="Péssimo (<30)")

    ax.plot(xs, ys_ip, color="#2563eb", linewidth=1.6, linestyle="--", marker="s", markersize=3.5, label="IP — Pavimento (70%)")
    ax.plot(xs, ys_ic, color="#d97706", linewidth=1.6, linestyle=":", marker="^", markersize=4, label="IC — Conservação (30%)")
    ax.plot(xs, ys_icm, color="#0f172a", linewidth=2.6, marker="o", markersize=5, label="ICM-AI Consolidado")

    for x, y in zip(xs, ys_icm):
        if y < 85:
            ax.annotate(f"{y:.0f}", (x, y), textcoords="offset points", xytext=(0, -12), ha="center", fontsize=7.5, fontweight="bold", color="#0f172a")

    ax.set_title("Perfil Longitudinal de Condição Viária — ICM-AI / IP / IC (Segmentos de 100 m)", fontsize=10.5, fontweight="bold", color="#0f172a", pad=8)
    ax.set_xlabel("Extensão Percorrida (km)", fontsize=8.5, color="#334155")
    ax.set_ylabel("Índice Estimativo (0 – 100)", fontsize=8.5, color="#334155")
    ax.set_ylim(0, 105)
    ax.grid(True, axis="both", zorder=0)
    ax.legend(loc="lower left", ncol=4, fontsize=7, frameon=True, facecolor="white", framealpha=0.92)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    p1 = charts_dir / f"{prefix}_chart_longitudinal.png"
    fig.savefig(p1, dpi=220)
    plt.close(fig)
    out_paths["longitudinal"] = p1

    # 2. GRÁFICO 2: Mapa Temático Georreferenciado do Trecho + Ocorrências
    fig, ax = plt.subplots(figsize=(8.6, 3.2), dpi=220)
    if frames:
        lat0 = frames[0]["lat"]
        lon0 = frames[0]["lon"]
        cos_lat = math.cos(math.radians(lat0))

        def to_xy(lat: float, lon: float) -> tuple[float, float]:
            return (lon - lon0) * 111320.0 * cos_lat, (lat - lat0) * 111320.0

        # Traçado colorido por segmento de 100 m
        color_map = {"Ótimo": "#16a34a", "Bom": "#65a30d", "Regular": "#eab308", "Ruim": "#f97316", "Péssimo": "#dc2626"}
        for s in segs:
            coords = s["geojson"].get("coordinates", [])
            if len(coords) >= 2:
                pts = [to_xy(c[1], c[0]) for c in coords]
                ax.plot([p[0] for p in pts], [p[1] for p in pts], color=color_map.get(s["condition_label"], "#16a34a"), linewidth=4.5, solid_capstyle="round", zorder=2)

        # Plota ocorrências por tipo
        plotted = set()
        for o in occs:
            ox, oy = to_xy(o["lat"], o["lon"])
            if is_unreadable_sign(o):
                lbl = "Placa ilegível / obstruída (?)" if "unr" not in plotted else None
                plotted.add("unr")
                ax.scatter([ox], [oy], marker="^", s=72, facecolor="#f59e0b", edgecolor="#0f172a", linewidth=1.0, zorder=5, label=lbl)
            elif o["category_group"] == "sinalizacao_vertical":
                lbl = "Placa identificada (CONTRAN)" if "sign" not in plotted else None
                plotted.add("sign")
                ax.scatter([ox], [oy], marker="o", s=58, facecolor="#2563eb", edgecolor="#ffffff", linewidth=1.0, zorder=5, label=lbl)
                if o.get("ocr_text"):
                    short = str(o["ocr_text"])[:18]
                    ax.annotate(short, (ox, oy), textcoords="offset points", xytext=(0, 8), ha="center", fontsize=6.5, color="#1e3a8a", fontweight="bold",
                                bbox=dict(boxstyle="round,pad=0.15", facecolor="white", edgecolor="#93c5fd", alpha=0.88))
            elif o["category_group"] == "pavimento":
                lbl = "Defeito de pavimento (DNIT)" if "pav" not in plotted else None
                plotted.add("pav")
                ax.scatter([ox], [oy], marker="s", s=62, facecolor="#ea580c", edgecolor="#ffffff", linewidth=1.0, zorder=6, label=lbl)
            else:
                lbl = "Alerta segurança / objeto" if "obj" not in plotted else None
                plotted.add("obj")
                ax.scatter([ox], [oy], marker="D", s=54, facecolor="#dc2626", edgecolor="#ffffff", linewidth=1.0, zorder=6, label=lbl)

        # Marcos de início e fim
        sx, sy = to_xy(frames[0]["lat"], frames[0]["lon"])
        ex, ey = to_xy(frames[-1]["lat"], frames[-1]["lon"])
        ax.annotate("INÍCIO\n(0,00 km)", (sx, sy), textcoords="offset points", xytext=(6, -24), fontsize=7, fontweight="bold", color="#0f172a")
        ax.annotate(f"FIM\n({data['kpis']['total_length_km']:.2f} km)", (ex, ey), textcoords="offset points", xytext=(-36, -24), fontsize=7, fontweight="bold", color="#0f172a")

        # Margem vertical legível para rodovias retilíneas
        all_y = [to_xy(f["lat"], f["lon"])[1] for f in frames] + [to_xy(o["lat"], o["lon"])[1] for o in occs]
        y_mid = (min(all_y) + max(all_y)) / 2.0
        y_span = max(75.0, (max(all_y) - min(all_y)) * 1.45)
        ax.set_ylim(y_mid - y_span / 2.0, y_mid + y_span / 2.0)

    ax.set_facecolor("#f8fafc")
    ax.set_title(f"Diagrama Unifilar Georreferenciado — {data['inspection']['highway_code']} ({data['km_ref_label']})", fontsize=10, fontweight="bold", color="#0f172a", pad=8)
    ax.set_xlabel("Deslocamento Leste–Oeste (m)", fontsize=8.5, color="#334155")
    ax.set_ylabel("Deslocamento Norte–Sul (m)", fontsize=8.5, color="#334155")
    ax.grid(True, alpha=0.6)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=4, fontsize=7.2, frameon=True, facecolor="white")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    p2 = charts_dir / f"{prefix}_chart_map.png"
    fig.savefig(p2, dpi=220, bbox_inches="tight")
    plt.close(fig)
    out_paths["map"] = p2

    # 3. GRÁFICO 3: Distribuição Percentual da Extensão por Conceito DNIT (Donut)
    fig, ax = plt.subplots(figsize=(4.2, 3.2), dpi=220)
    order = ["Ótimo", "Bom", "Regular", "Ruim", "Péssimo"]
    palette = {"Ótimo": "#16a34a", "Bom": "#84cc16", "Regular": "#eab308", "Ruim": "#f97316", "Péssimo": "#dc2626"}
    dist = data["kpis"]["concept_distribution_100m"]
    labels = [c for c in order if dist.get(c, 0) > 0]
    vals = [dist[c] for c in labels]
    cols = [palette[c] for c in labels]

    if vals:
        wedges, texts, autotexts = ax.pie(
            vals,
            labels=labels,
            colors=cols,
            autopct="%1.0f%%",
            startangle=90,
            pctdistance=0.76,
            wedgeprops=dict(width=0.42, edgecolor="white", linewidth=2),
            textprops=dict(fontsize=8, color="#1e293b", fontweight="bold"),
        )
        for at in autotexts:
            at.set_color("white")
            at.set_fontsize(8)
        ax.text(0, 0.06, f"{data['kpis']['avg_icm_100m']:.1f}", ha="center", va="center", fontsize=15, fontweight="bold", color="#0f172a")
        ax.text(0, -0.18, "ICM-AI Médio", ha="center", va="center", fontsize=7.5, color="#64748b")
    ax.set_title("Distribuição dos Segmentos (100 m)\npor Conceito DNIT", fontsize=9.5, fontweight="bold", color="#0f172a", pad=6)
    fig.tight_layout()
    p3 = charts_dir / f"{prefix}_chart_distribution.png"
    fig.savefig(p3, dpi=220)
    plt.close(fig)
    out_paths["distribution"] = p3

    # 4. GRÁFICO 4: Ocorrências por Classe DNIT/CONTRAN + Qualidade da Sinalização
    fig, ax = plt.subplots(figsize=(4.4, 3.2), dpi=220)
    cat_labels_pt = {
        "placa_indicacao": "Placa Indicação",
        "placa_regulamentacao": "Placa Regulamentação",
        "marco_quilometrico": "Marco Quilométrico",
        "placa_advertencia": "Placa Advertência",
        "placa_ilegivel": "Placa Ilegível (?)",
        "trinca_isolada": "Trinca Isolada (FI)",
        "trinca_jacare": "Trinca Jacaré (J)",
        "panela": "Panela / Buraco (P)",
        "remendo": "Remendo (R)",
        "objeto_caido": "Objeto / Obstáculo",
        "defensa_metalica": "Defensa Metálica",
    }
    counts = Counter()
    for o in occs:
        key = "placa_ilegivel" if is_unreadable_sign(o) else o["category_dnit"]
        counts[cat_labels_pt.get(key, key)] += 1

    if counts:
        items = counts.most_common()
        names = [k for k, _ in items][::-1]
        vals = [v for _, v in items][::-1]
        bar_cols = []
        for nm in names:
            if "Ilegível" in nm:
                bar_cols.append("#f59e0b")
            elif "Placa" in nm or "Marco" in nm:
                bar_cols.append("#2563eb")
            elif "Objeto" in nm:
                bar_cols.append("#dc2626")
            else:
                bar_cols.append("#ea580c")
        bars = ax.barh(names, vals, color=bar_cols, edgecolor="none", height=0.62)
        for b, v in zip(bars, vals):
            ax.text(v + 0.15, b.get_y() + b.get_height() / 2, str(v), va="center", fontsize=8, fontweight="bold", color="#0f172a")
        ax.set_xlim(0, max(vals) + 1.8)
    ax.set_title("Ocorrências Auditadas por Classe\n(DNIT / CONTRAN)", fontsize=9.5, fontweight="bold", color="#0f172a", pad=6)
    ax.set_xlabel("Quantidade", fontsize=8, color="#334155")
    ax.tick_params(axis="y", labelsize=7.8)
    ax.grid(True, axis="x", alpha=0.6)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    p4 = charts_dir / f"{prefix}_chart_pathology.png"
    fig.savefig(p4, dpi=220)
    plt.close(fig)
    out_paths["pathology"] = p4

    return out_paths


# ---------------------------------------------------------------------------
# Redação Técnica via LLM Local (sempre ancorada nos números do PostGIS)
# ---------------------------------------------------------------------------

def generate_llm_narrative(data: dict[str, Any], base_url: str, model_name: str) -> str:
    compact_context = {
        "inspection": data["inspection"],
        "km_ref_label": data["km_ref_label"],
        "kpis": data["kpis"],
        "audit_findings": data["audit_findings"],
        "worst_segments_100m": data["worst_segments_100m"],
        "occurrences": [
            {
                "occ_code": o["occ_code"],
                "frame": o["frame_filename"],
                "km": round(o["km_offset_m"] / 1000.0, 2),
                "grupo": o["category_group"],
                "classe_dnit": o["category_dnit"],
                "ilegivel": is_unreadable_sign(o),
                "severidade": o["severity"],
                "area_m2": o["est_area_m2"],
                "ocr": o["ocr_text"],
                "condicao_placa": (
                    "legivel"
                    if (o["category_group"] == "sinalizacao_vertical" and not is_unreadable_sign(o) and (o.get("sign_condition") or "").lower() == "ilegivel")
                    else o["sign_condition"]
                ),
            }
            for o in data["occurrences"][:50]
        ],
    }

    prompt = (
        "Redija o Parecer Técnico Consolidado (DNIT / TCU) usando EXCLUSIVAMENTE os dados verificados abaixo:\n\n"
        + json.dumps(compact_context, ensure_ascii=False, indent=2)
    )

    try:
        with httpx.Client(base_url=base_url, timeout=180.0) as client:
            resp = client.post(
                "/v1/chat/completions",
                json={
                    "model": model_name,
                    "temperature": 0.15,
                    "max_tokens": 1800,
                    "messages": [
                        {"role": "system", "content": LLM_REPORT_SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                },
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        print(f"[Stage 7][AVISO] LLM indisponível ({exc}); gerando parecer determinístico estruturado.")
        return build_deterministic_fallback_markdown(data)


def build_deterministic_fallback_markdown(data: dict[str, Any]) -> str:
    insp = data["inspection"]
    k = data["kpis"]
    ws = insp.get("weather_summary") or {}
    return "\n".join([
        "## 1. Diagnóstico Executivo do Trecho Inspecionado",
        f"Inspecionou-se extensão de **{k['total_length_km']:.3f} km** da rodovia **{insp['highway_code']}** "
        f"({data['km_ref_label']}), totalizando **{k['total_frames']} capturas 360° georreferenciadas** e "
        f"**{k['total_occurrences']} ocorrências auditadas**. O trecho atingiu **ICM-AI médio de {k['avg_icm_100m']:.1f}/100** "
        f"(IP={k['avg_ip_100m']:.1f} · IC={k['avg_ic_100m']:.1f}), enquadrando-se no conceito **{k['overall_concept']} (IES {k['overall_ies_code']})**.",
        "",
        "## 2. Avaliação Funcional do Pavimento (IP) e Conservação (IC / ICM-AI)",
        f"Foram identificados **{k['pavement_defects_count']} defeitos superficiais no pavimento** ({k['pavement_damaged_area_m2']:.2f} m² estimados), "
        f"resultando em ICPF estimativo de **{k['overall_icpf_est']:.2f}/5,0** e recomendação de **{k['overall_intervention']}**.",
        "",
        "## 3. Análise da Sinalização Vertical e Horizontal (CONTRAN / DNIT)",
        f"O inventário vertical totalizou **{k['vertical_signs_count']} placas** ({k['signs_legible_count']} legíveis e "
        f"**{k['signs_unreadable_count']} sinalizadas como ilegíveis/obstruídas**).",
        "",
        "## 4. Riscos Imediatos à Segurança Viária e Condições da Coleta",
        f"Registraram-se **{k['safety_alerts_count']} alertas de segurança imediata** (objetos/obstáculos na via ou acostamento). "
        f"A coleta ocorreu sob clima **{ws.get('dominant_weather', 'nublado')}** com **{ws.get('wet_road_pct', 0)}%** dos frames em pista molhada.",
        "",
        "## 5. Encaminhamentos e Recomendações Priorizadas ao Gestor",
        "Priorizar remoção imediata de objetos na faixa de domínio, roçada/inspeção de retrorrefletividade nas placas ilegíveis e selagem localizada das trincas.",
    ])


# ---------------------------------------------------------------------------
# Renderização HTML & PDF Editorial (WeasyPrint)
# ---------------------------------------------------------------------------

def markdown_to_simple_html(md: str) -> str:
    out: list[str] = []
    in_list = False
    for raw_line in md.splitlines():
        line = raw_line.strip()
        if not line:
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        esc = html.escape(line)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"`(.+?)`", r"<code>\1</code>", esc)
        if esc.startswith("### "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h3>{esc[4:]}</h3>")
        elif esc.startswith("## "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h2>{esc[3:]}</h2>")
        elif esc.startswith("# "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h2>{esc[2:]}</h2>")
        elif esc.startswith("- ") or esc.startswith("* "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{esc[2:]}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<p>{esc}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def file_to_data_uri(path_or_str: str | Path | None, mime: str = "image/jpeg") -> str:
    if not path_or_str:
        return ""
    p = Path(path_or_str)
    if not p.exists():
        return ""
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_html_report(data: dict[str, Any], markdown_body: str, chart_paths: dict[str, Path]) -> str:
    insp = data["inspection"]
    k = data["kpis"]
    ws = insp.get("weather_summary") or {}
    narrative_html = markdown_to_simple_html(markdown_body)

    # URIs dos 4 gráficos
    ch_long = file_to_data_uri(chart_paths.get("longitudinal"), "image/png")
    ch_map = file_to_data_uri(chart_paths.get("map"), "image/png")
    ch_dist = file_to_data_uri(chart_paths.get("distribution"), "image/png")
    ch_path = file_to_data_uri(chart_paths.get("pathology"), "image/png")

    # Matriz de Achados TCU
    finding_rows = []
    for f in data["audit_findings"]:
        prio_cls = "badge-crit" if "Alta" in f["priority"] else ("badge-warn" if "Média" in f["priority"] else "badge-info")
        finding_rows.append(
            f"<tr>"
            f"<td><strong>{html.escape(f['id'])}</strong></td>"
            f"<td><strong>{html.escape(f['title'])}</strong><br/><span class='muted'>{html.escape(f['evidence'])}</span></td>"
            f"<td>{html.escape(f['criteria'])}</td>"
            f"<td>{html.escape(f['risk'])}</td>"
            f"<td>{html.escape(f['action'])}<br/><span class='badge {prio_cls}' style='margin-top:4px;'>{html.escape(f['priority'])}</span></td>"
            f"</tr>"
        )

    # Tabela de segmentos 100 m
    seg_rows = []
    for s in data["segments_100m"]:
        bcls = {"Ótimo": "badge-opt", "Bom": "badge-good", "Regular": "badge-warn", "Ruim": "badge-bad", "Péssimo": "badge-crit"}.get(s["condition_label"], "badge-good")
        seg_rows.append(
            f"<tr>"
            f"<td><strong>Seg {s['segment_index'] + 1:02d}</strong></td>"
            f"<td>{s['start_m']:.0f} – {s['end_m']:.0f} m</td>"
            f"<td>{s['occurrence_count']}</td>"
            f"<td>{s['ip_score']:.1f}</td>"
            f"<td>{s['ic_score']:.1f}</td>"
            f"<td><strong>{s['icm_score']:.1f}</strong></td>"
            f"<td><span class='badge {bcls}'>{html.escape(s['ies_code'])} · {html.escape(s['condition_label'])}</span></td>"
            f"<td>{html.escape(s['intervention'])}</td>"
            f"</tr>"
        )

    # Tabela B: Inventário de Sinalização Vertical (CONTRAN)
    sign_rows = []
    for o in data["occurrences"]:
        if o["category_group"] != "sinalizacao_vertical":
            continue
        unr = is_unreadable_sign(o)
        status_badge = "<span class='badge badge-warn'>⚠ ILEGÍVEL / N/D</span>" if unr else "<span class='badge badge-good'>LEGÍVEL</span>"
        sign_rows.append(
            f"<tr>"
            f"<td><strong>{html.escape(o['occ_code'])}</strong></td>"
            f"<td>{o['km_offset_m']/1000:.3f} km</td>"
            f"<td>{html.escape(o['category_dnit'])}</td>"
            f"<td>{html.escape(o['ocr_text'] or '—')}</td>"
            f"<td>{o['est_width_m']:.2f} × {o['est_length_m']:.2f} m ({o['est_area_m2']:.2f} m²)</td>"
            f"<td>{o['distance_m']:.1f} m</td>"
            f"<td>{status_badge}</td>"
            f"<td>{o['lat']:.5f}, {o['lon']:.5f}</td>"
            f"</tr>"
        )

    # Tabela C: Pavimento e Alertas de Segurança
    defect_rows = []
    for o in data["occurrences"]:
        if o["category_group"] == "sinalizacao_vertical":
            continue
        scls = f"sev-{o['severity']}"
        defect_rows.append(
            f"<tr>"
            f"<td><strong>{html.escape(o['occ_code'])}</strong></td>"
            f"<td>{o['km_offset_m']/1000:.3f} km</td>"
            f"<td>{html.escape(o['category_group'])} / {html.escape(o['category_dnit'])}</td>"
            f"<td><span class='badge {scls}'>{html.escape(o['severity'].upper())}</span></td>"
            f"<td>{o['distance_m']:.1f} m</td>"
            f"<td>{o['est_area_m2']:.2f} m²</td>"
            f"<td>{o['lat']:.5f}, {o['lon']:.5f}</td>"
            f"<td>{html.escape((o['description_pt'] or '')[:95])}</td>"
            f"</tr>"
        )

    # Anexo D: Caderno Fotográfico Auditável (cards limpos, sem quebrar no meio da página)
    photo_cards = []
    for o in data["occurrences"]:
        ann_uri = file_to_data_uri(o.get("annotated_path"))
        crop_uri = file_to_data_uri(o.get("crop_path"))
        unr_tag = " <span class='badge badge-warn'>⚠ ILEGÍVEL / TIPO N/D</span>" if is_unreadable_sign(o) else ""
        photo_cards.append(
            f"<div class='photo-card'>"
            f"  <div class='photo-header'>"
            f"    <div><strong>{html.escape(o['occ_code'])}</strong> · {html.escape(o['category_dnit'])}{unr_tag}</div>"
            f"    <div class='muted'>KM {o['km_offset_m']/1000:.3f} · GPS ({o['lat']:.5f}, {o['lon']:.5f}) · {html.escape(o['frame_filename'] or '')} ({html.escape(o['view_type'] or '')})</div>"
            f"  </div>"
            f"  <div class='photo-grid'>"
            f"    <div class='img-box'><img src='{ann_uri}' alt='Contexto'/><div class='cap'>Vista retilínea calibrada · Distância: {o['distance_m']:.1f} m</div></div>"
            f"    <div class='img-box'><img src='{crop_uri}' alt='Recorte'/><div class='cap'>Recorte ampliado · {o['est_width_m']:.2f}×{o['est_length_m']:.2f} m ({o['est_area_m2']:.2f} m²) · {o['evidence_count']} evid.</div></div>"
            f"  </div>"
            f"  <div class='photo-desc'>"
            f"    {'<strong>OCR:</strong> <code>' + html.escape(o['ocr_text']) + '</code> · ' if o.get('ocr_text') else ''}"
            f"    {html.escape(o['description_pt'] or '')}"
            f"  </div>"
            f"</div>"
        )

    dt_fmt = data["generated_at"][:19].replace("T", " ") + " UTC"
    cap_fmt = (insp.get("captured_at") or "n/d")[:19].replace("T", " ")

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <title>Relatório Técnico DNIT/TCU — {html.escape(insp['highway_code'])} ({html.escape(insp['name'])})</title>
  <style>
    @page {{
      size: A4 portrait;
      margin: 20mm 14mm 18mm 14mm;
      @top-left {{
        content: "RELATÓRIO TÉCNICO DE INSPEÇÃO VIÁRIA — LVC-AI / ICM-AI (DNIT / TCU)";
        font-family: DejaVu Sans, Arial, sans-serif;
        font-size: 7.5pt;
        color: #64748b;
        border-bottom: 0.5pt solid #cbd5e1;
        padding-bottom: 3pt;
      }}
      @top-center {{
        content: "";
        border-bottom: 0.5pt solid #cbd5e1;
        padding-bottom: 3pt;
      }}
      @top-right {{
        content: "{html.escape(insp['highway_code'])} · {html.escape(insp['name'])}";
        font-family: DejaVu Sans, Arial, sans-serif;
        font-size: 7.5pt;
        font-weight: bold;
        color: #1e3a8a;
        border-bottom: 0.5pt solid #cbd5e1;
        padding-bottom: 3pt;
      }}
      @bottom-left {{
        content: "Cadeia de Evidências SHA-256: {data['evidence_hash']} · Emissão: {dt_fmt}";
        font-family: DejaVu Sans, Arial, sans-serif;
        font-size: 7pt;
        color: #64748b;
        border-top: 0.5pt solid #cbd5e1;
        padding-top: 3pt;
      }}
      @bottom-center {{
        content: "";
        border-top: 0.5pt solid #cbd5e1;
        padding-top: 3pt;
      }}
      @bottom-right {{
        content: "Página " counter(page) " de " counter(pages);
        font-family: DejaVu Sans, Arial, sans-serif;
        font-size: 7.5pt;
        font-weight: bold;
        color: #334155;
        border-top: 0.5pt solid #cbd5e1;
        padding-top: 3pt;
      }}
    }}
    @page :first {{
      margin: 0;
      @top-left {{ content: none; }}
      @top-center {{ content: none; }}
      @top-right {{ content: none; }}
      @bottom-left {{ content: none; }}
      @bottom-center {{ content: none; }}
      @bottom-right {{ content: none; }}
    }}

    * {{ box-sizing: border-box; }}
    body {{
      font-family: DejaVu Sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif;
      color: #1e293b;
      line-height: 1.48;
      font-size: 9.2pt;
      margin: 0;
      padding: 0;
      background: #ffffff;
    }}

    /* CAPA INSTITUCIONAL */
    .cover {{
      width: 210mm;
      height: 297mm;
      padding: 0;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      page-break-after: always;
      background: #ffffff;
    }}
    .cover-banner {{
      background: linear-gradient(135deg, #0b1f3a 0%, #163a6b 65%, #1d4ed8 100%);
      color: #ffffff;
      padding: 26mm 18mm 20mm 18mm;
      border-bottom: 5px solid #eab308;
    }}
    .cover-kicker {{
      font-size: 8.5pt;
      letter-spacing: 1.6px;
      text-transform: uppercase;
      color: #93c5fd;
      font-weight: bold;
      margin-bottom: 10px;
    }}
    .cover-title {{
      font-size: 22pt;
      font-weight: 800;
      line-height: 1.18;
      margin: 0 0 10px 0;
    }}
    .cover-sub {{
      font-size: 11pt;
      color: #e2e8f0;
      margin: 0;
    }}
    .cover-body {{
      padding: 14mm 18mm;
      flex: 1;
    }}
    .cover-kpi-row {{
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 10px;
      margin-bottom: 18px;
    }}
    .cover-kpi {{
      border: 1px solid #cbd5e1;
      border-top: 4px solid #1d4ed8;
      border-radius: 6px;
      padding: 10px 12px;
      background: #f8fafc;
    }}
    .cover-kpi.ok {{ border-top-color: #16a34a; }}
    .cover-kpi.warn {{ border-top-color: #f59e0b; }}
    .cover-kpi.crit {{ border-top-color: #dc2626; }}
    .cover-kpi .lbl {{ font-size: 7.2pt; text-transform: uppercase; color: #64748b; letter-spacing: 0.4px; }}
    .cover-kpi .val {{ font-size: 16pt; font-weight: 800; color: #0f172a; margin-top: 3px; }}
    .cover-kpi .hint {{ font-size: 7.5pt; color: #475569; margin-top: 2px; }}

    .ficha {{
      width: 100%;
      border-collapse: collapse;
      margin-top: 10px;
      font-size: 8.8pt;
    }}
    .ficha th {{
      width: 34%;
      background: #f1f5f9;
      color: #0f172a;
      font-weight: 700;
      text-align: left;
      padding: 7px 10px;
      border: 1px solid #cbd5e1;
    }}
    .ficha td {{
      padding: 7px 10px;
      border: 1px solid #cbd5e1;
      color: #1e293b;
    }}
    .callout {{
      margin-top: 16px;
      background: #eff6ff;
      border: 1px solid #bfdbfe;
      border-left: 4px solid #1d4ed8;
      border-radius: 5px;
      padding: 10px 12px;
      font-size: 8.3pt;
      color: #1e3a8a;
    }}
    .cover-footer {{
      padding: 8mm 18mm 12mm 18mm;
      border-top: 1px solid #e2e8f0;
      font-size: 7.8pt;
      color: #64748b;
      display: flex;
      justify-content: space-between;
    }}

    /* MIOLO EDITORIAL */
    .section-title {{
      font-size: 12pt;
      font-weight: 800;
      color: #0b1f3a;
      border-bottom: 2px solid #1d4ed8;
      padding-bottom: 4px;
      margin: 16px 0 10px 0;
      page-break-after: avoid;
      text-transform: uppercase;
      letter-spacing: 0.3px;
    }}
    h2 {{
      font-size: 10.8pt;
      font-weight: 700;
      color: #0b1f3a;
      border-left: 4px solid #1d4ed8;
      padding-left: 8px;
      margin: 14px 0 6px 0;
      page-break-after: avoid;
    }}
    h3 {{ font-size: 9.8pt; color: #1e3a8a; margin: 10px 0 4px 0; }}
    p {{ margin: 0 0 7px 0; text-align: justify; }}
    ul {{ margin: 4px 0 8px 0; padding-left: 18px; }}
    li {{ margin-bottom: 3px; }}

    .kpi-strip {{
      display: grid;
      grid-template-columns: repeat(5, 1fr);
      gap: 7px;
      margin: 8px 0 14px 0;
    }}
    .kpi-mini {{
      border: 1px solid #cbd5e1;
      border-radius: 5px;
      padding: 7px 8px;
      background: #f8fafc;
      text-align: center;
    }}
    .kpi-mini .lbl {{ font-size: 6.8pt; text-transform: uppercase; color: #64748b; }}
    .kpi-mini .val {{ font-size: 12.5pt; font-weight: 800; color: #0f172a; margin-top: 2px; }}

    .chart-box {{
      border: 1px solid #cbd5e1;
      border-radius: 6px;
      padding: 8px;
      margin-bottom: 12px;
      background: #ffffff;
      page-break-inside: avoid;
    }}
    .chart-box img {{ width: 100%; display: block; }}
    .chart-two {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
      margin-bottom: 12px;
      page-break-inside: avoid;
    }}
    .chart-cap {{
      font-size: 7.6pt;
      color: #64748b;
      margin-top: 4px;
      text-align: center;
    }}

    table.data-table {{
      width: 100%;
      border-collapse: collapse;
      margin: 8px 0 14px 0;
      font-size: 7.8pt;
    }}
    table.data-table th {{
      background: #0b1f3a;
      color: #ffffff;
      font-weight: 700;
      padding: 5px 6px;
      text-align: left;
      border: 1px solid #0b1f3a;
    }}
    table.data-table td {{
      padding: 5px 6px;
      border: 1px solid #cbd5e1;
      vertical-align: top;
    }}
    table.data-table thead {{ display: table-header-group; }}
    table.data-table tr {{ page-break-inside: avoid; }}
    table.data-table tbody tr:nth-child(even) {{ background: #f8fafc; }}
    .muted {{ color: #64748b; font-size: 7.4pt; }}

    .badge {{
      display: inline-block;
      padding: 1.5px 6px;
      border-radius: 999px;
      font-size: 7pt;
      font-weight: 700;
      white-space: nowrap;
    }}
    .badge-opt {{ background: #dcfce7; color: #14532d; }}
    .badge-good, .sev-low {{ background: #ecfccb; color: #365314; }}
    .badge-warn, .sev-medium {{ background: #fef3c7; color: #92400e; }}
    .badge-bad, .sev-high {{ background: #ffedd5; color: #9a3412; }}
    .badge-crit, .sev-critical {{ background: #fee2e2; color: #991b1b; }}
    .badge-info {{ background: #dbeafe; color: #1e40af; }}

    .page-break {{ page-break-before: always; }}

    .photo-card {{
      border: 1px solid #cbd5e1;
      border-radius: 6px;
      margin-bottom: 10px;
      page-break-inside: avoid;
      overflow: hidden;
    }}
    .photo-header {{
      background: #f1f5f9;
      padding: 5px 9px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 8pt;
      border-bottom: 1px solid #cbd5e1;
    }}
    .photo-grid {{
      display: grid;
      grid-template-columns: 1.45fr 1fr;
      gap: 7px;
      padding: 7px;
      background: #ffffff;
    }}
    .img-box img {{
      width: 100%;
      max-height: 155px;
      object-fit: contain;
      border-radius: 4px;
      background: #0f172a;
      display: block;
    }}
    .cap {{ font-size: 7pt; color: #64748b; text-align: center; margin-top: 3px; }}
    .photo-desc {{
      padding: 5px 9px 7px;
      font-size: 8pt;
      border-top: 1px solid #e2e8f0;
      background: #f8fafc;
    }}
    code {{
      font-family: DejaVu Sans Mono, monospace;
      background: #e2e8f0;
      padding: 1px 4px;
      border-radius: 3px;
      font-size: 7.6pt;
    }}
  </style>
</head>
<body>

  <!-- ==================== CAPA INSTITUCIONAL ==================== -->
  <section class="cover">
    <div class="cover-banner">
      <div class="cover-kicker">Auditoria &amp; Engenharia Rodoviária · Padrão DNIT / TCU</div>
      <h1 class="cover-title">RELATÓRIO TÉCNICO DE INSPEÇÃO VIÁRIA<br/>LVC-AI &amp; ICM-AI</h1>
      <p class="cover-sub">
        Rodovia <strong>{html.escape(insp['highway_code'])}</strong> · Levantamento <strong>{html.escape(insp['name'])}</strong> · {html.escape(data['km_ref_label'])}
      </p>
    </div>

    <div class="cover-body">
      <div class="cover-kpi-row">
        <div class="cover-kpi ok">
          <div class="lbl">ICM-AI Médio (100m)</div>
          <div class="val">{k['avg_icm_100m']:.1f}<span style="font-size:9pt;color:#64748b;">/100</span></div>
          <div class="hint">Conceito: <strong>{html.escape(k['overall_concept'])} (IES {html.escape(k['overall_ies_code'])})</strong></div>
        </div>
        <div class="cover-kpi">
          <div class="lbl">Pavimento (IP · 70%)</div>
          <div class="val">{k['avg_ip_100m']:.1f}</div>
          <div class="hint">ICPF est.: {k['overall_icpf_est']:.2f}/5,0 · {k['pavement_defects_count']} defeitos</div>
        </div>
        <div class="cover-kpi warn">
          <div class="lbl">Conservação (IC · 30%)</div>
          <div class="val">{k['avg_ic_100m']:.1f}</div>
          <div class="hint">{k['vertical_signs_count']} placas ({k['signs_unreadable_count']} ilegíveis)</div>
        </div>
        <div class="cover-kpi crit">
          <div class="lbl">Alertas Segurança</div>
          <div class="val">{k['safety_alerts_count']}</div>
          <div class="hint">{k['total_occurrences']} ocorrências auditadas</div>
        </div>
      </div>

      <h3 style="margin-top:4px;text-transform:uppercase;font-size:8.5pt;color:#334155;">Ficha Técnica da Inspeção</h3>
      <table class="ficha">
        <tr><th>Rodovia / Trecho</th><td><strong>{html.escape(insp['highway_code'])}</strong> — {html.escape(data['km_ref_label'])}</td></tr>
        <tr><th>Extensão Avaliada</th><td>{k['total_length_km']:.3f} km ({k['segments_100m_count']} segmentos homogêneos de 100 m)</td></tr>
        <tr><th>Data da Coleta em Campo</th><td>{html.escape(cap_fmt)} · Velocidade média: {k['avg_speed_kmh']} km/h · {k['total_frames']} esferas 360°</td></tr>
        <tr><th>Equipamento &amp; Calibração</th><td>{html.escape(insp['camera_model'])} (5760×2880 px, 6 câmeras virtuais retilíneas = 360° total, altura {insp['camera_height_m']} m)</td></tr>
        <tr><th>Condições Climáticas</th><td>Predominante: <strong>{html.escape(str(ws.get('dominant_weather', 'n/d')))}</strong> · Pista molhada em <strong>{ws.get('wet_road_pct', 0)}%</strong> dos pontos</td></tr>
        <tr><th>Normativos de Referência</th><td>DNIT 005/2003-TER · DNIT 008/2003-PRO (LVC) · Resolução DNIT nº 5/2022 (ICM) · Manuais CONTRAN · NAT/TCU</td></tr>
        <tr><th>Pipeline de Auditoria IA</th><td>RDD2022 + Pothole-Seg + TrafficSign YOLO + Grounding DINO + SAM + Depth Anything V2 + Qwen3-VL-8B-FP8 + RapidOCR</td></tr>
        <tr><th>Integridade das Evidências</th><td>ID Inspeção: <code>{insp['id'][:8]}</code> · Hash Cadeia de Evidências (SHA-256): <code>{data['evidence_hash']}</code></td></tr>
      </table>

      <div class="callout">
        <strong>Nota Metodológica (Transparência TCU):</strong> Os indicadores <strong>IP</strong>, <strong>IC</strong>, <strong>ICM-AI</strong> e <strong>ICPF/IES estimativos</strong> são calculados de forma <strong>100% determinística em banco geoespacial PostGIS</strong> a partir das ocorrências visualmente auditadas, com rastreabilidade integral por GPS, recorte fotográfico e vista calibrada. Por tratar-se de levantamento óptico automatizado (LVC-AI), não substitui ensaios destrutivos ou medições de flecha com treliça/perfilômetro (DNIT 006/2003-PRO), atuando como instrumento objetivo de triagem, fiscalização e priorização de manutenção.
      </div>
    </div>

    <div class="cover-footer">
      <span>Road Mapping Brasil · Plataforma de Inteligência Rodoviária</span>
      <span>Emissão: {dt_fmt}</span>
    </div>
  </section>

  <!-- ==================== SEÇÃO 1: GRÁFICOS E DIAGNÓSTICO VISUAL ==================== -->
  <div class="section-title">1. Painel Analítico e Perfil Longitudinal (ICM-AI / DNIT)</div>

  <div class="kpi-strip">
    <div class="kpi-mini"><div class="lbl">Extensão</div><div class="val">{k['total_length_km']:.2f} km</div></div>
    <div class="kpi-mini"><div class="lbl">ICM-AI Médio</div><div class="val">{k['avg_icm_100m']:.1f}</div></div>
    <div class="kpi-mini"><div class="lbl">IP (Pavimento)</div><div class="val">{k['avg_ip_100m']:.1f}</div></div>
    <div class="kpi-mini"><div class="lbl">IC (Conservação)</div><div class="val">{k['avg_ic_100m']:.1f}</div></div>
    <div class="kpi-mini"><div class="lbl">Área Degradada</div><div class="val">{k['pavement_damaged_area_m2']:.2f} m²</div></div>
  </div>

  <div class="chart-box">
    <img src="{ch_long}" alt="Perfil Longitudinal ICM-AI" />
    <div class="chart-cap">Figura 1 — Evolução longitudinal do ICM-AI (70% IP + 30% IC) por segmentos de 100 m sobre as faixas de conceito DNIT.</div>
  </div>

  <div class="chart-box">
    <img src="{ch_map}" alt="Diagrama Unifilar Georreferenciado" />
    <div class="chart-cap">Figura 2 — Mapa temático unifilar georreferenciado com coloração por condição do segmento e posicionamento real das ocorrências.</div>
  </div>

  <div class="chart-two">
    <div class="chart-box" style="margin-bottom:0;">
      <img src="{ch_dist}" alt="Distribuição por Conceito DNIT" />
      <div class="chart-cap">Figura 3 — Proporção da extensão (segmentos de 100 m) por conceito DNIT.</div>
    </div>
    <div class="chart-box" style="margin-bottom:0;">
      <img src="{ch_path}" alt="Frequência por Classe DNIT/CONTRAN" />
      <div class="chart-cap">Figura 4 — Distribuição quantitativa das ocorrências verificadas por classe.</div>
    </div>
  </div>

  <!-- ==================== SEÇÃO 2: MATRIZ DE ACHADOS TCU ==================== -->
  <div class="section-title">2. Matriz de Achados de Auditoria (Padrão NAT / TCU)</div>
  <table class="data-table">
    <thead>
      <tr>
        <th style="width:5%;">ID</th>
        <th style="width:27%;">Achado &amp; Evidências Verificadas</th>
        <th style="width:21%;">Critério Normativo</th>
        <th style="width:22%;">Efeito / Risco Viário</th>
        <th style="width:25%;">Encaminhamento &amp; Prioridade</th>
      </tr>
    </thead>
    <tbody>{''.join(finding_rows)}</tbody>
  </table>

  <!-- ==================== SEÇÃO 3: PARECER TÉCNICO CONSOLIDADO (LLM) ==================== -->
  <div class="section-title">3. Parecer Técnico Consolidado</div>
  {narrative_html}

  <!-- ==================== ANEXO A: SEGMENTOS HOMOGÊNEOS ==================== -->
  <div class="page-break"></div>
  <div class="section-title">Anexo A — Apuração Determinística por Segmentos Homogêneos (100 m)</div>
  <table class="data-table">
    <thead>
      <tr>
        <th>Seg.</th>
        <th>Extensão</th>
        <th>Ocorr.</th>
        <th>IP (70%)</th>
        <th>IC (30%)</th>
        <th>ICM-AI</th>
        <th>IES / Conceito</th>
        <th>Intervenção Sugerida (DNIT 008/2003)</th>
      </tr>
    </thead>
    <tbody>{''.join(seg_rows)}</tbody>
  </table>

  <!-- ==================== ANEXO B: INVENTÁRIO DE SINALIZAÇÃO ==================== -->
  <div class="section-title">Anexo B — Inventário de Sinalização Vertical (Padrão CONTRAN)</div>
  <table class="data-table">
    <thead>
      <tr>
        <th>Código</th>
        <th>KM Rel.</th>
        <th>Classe CONTRAN</th>
        <th>Texto OCR</th>
        <th>Dimensões / Área</th>
        <th>Dist.</th>
        <th>Legibilidade</th>
        <th>GPS (Lat, Lon)</th>
      </tr>
    </thead>
    <tbody>{''.join(sign_rows) or '<tr><td colspan="8">Nenhuma placa vertical registrada.</td></tr>'}</tbody>
  </table>

  <!-- ==================== ANEXO C: PAVIMENTO E SEGURANÇA ==================== -->
  <div class="section-title">Anexo C — Cadastro de Patologias de Pavimento e Alertas de Segurança</div>
  <table class="data-table">
    <thead>
      <tr>
        <th>Código</th>
        <th>KM Rel.</th>
        <th>Classe DNIT</th>
        <th>Sev.</th>
        <th>Dist.</th>
        <th>Área Est.</th>
        <th>GPS (Lat, Lon)</th>
        <th>Descrição Auditada</th>
      </tr>
    </thead>
    <tbody>{''.join(defect_rows) or '<tr><td colspan="8">Nenhuma patologia de pavimento ou alerta de segurança registrado.</td></tr>'}</tbody>
  </table>

  <!-- ==================== ANEXO D: CADERNO FOTOGRÁFICO ==================== -->
  <div class="page-break"></div>
  <div class="section-title">Anexo D — Caderno Fotográfico Auditável (Cadeia de Evidências)</div>
  {''.join(photo_cards)}

</body>
</html>"""


def export_gis_and_csv(data: dict[str, Any], out_dir: Path, prefix: str) -> dict[str, Path]:
    features: list[dict[str, Any]] = []
    for s in data["segments_100m"]:
        features.append(
            {
                "type": "Feature",
                "geometry": s["geojson"],
                "properties": {
                    "feature_type": "road_segment_100m",
                    "segment_index": s["segment_index"],
                    "start_m": s["start_m"],
                    "end_m": s["end_m"],
                    "ip_score": s["ip_score"],
                    "ic_score": s["ic_score"],
                    "icm_score": s["icm_score"],
                    "ies_code": s["ies_code"],
                    "condition_label": s["condition_label"],
                    "intervention": s["intervention"],
                    "occurrence_count": s["occurrence_count"],
                },
            }
        )
    for o in data["occurrences"]:
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [o["lon"], o["lat"]]},
                "properties": {
                    "feature_type": "occurrence",
                    "occ_code": o["occ_code"],
                    "category_group": o["category_group"],
                    "category_dnit": o["category_dnit"],
                    "unreadable_sign": is_unreadable_sign(o),
                    "severity": o["severity"],
                    "km_offset_m": o["km_offset_m"],
                    "distance_m": o["distance_m"],
                    "est_area_m2": o["est_area_m2"],
                    "ocr_text": o["ocr_text"],
                    "description_pt": o["description_pt"],
                    "frame_filename": o["frame_filename"],
                },
            }
        )
    geojson_path = out_dir / f"{prefix}.geojson"
    geojson_path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    kml = ET.Element("kml", xmlns="http://www.opengis.net/kml/2.2")
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = f"Inspeção {data['inspection']['name']} ({data['inspection']['highway_code']})"
    route_pm = ET.SubElement(doc, "Placemark")
    ET.SubElement(route_pm, "name").text = "Traçado Inspecionado"
    ls = ET.SubElement(route_pm, "LineString")
    ET.SubElement(ls, "coordinates").text = " ".join(
        f"{f['lon']},{f['lat']},{f.get('altitude_m') or 0}" for f in data["frames"]
    )
    for o in data["occurrences"]:
        pm = ET.SubElement(doc, "Placemark")
        ET.SubElement(pm, "name").text = f"{o['occ_code']} - {o['category_dnit']} ({o['severity']})"
        ET.SubElement(pm, "description").text = (
            f"KM {o['km_offset_m']/1000:.3f} | Dist: {o['distance_m']}m | Área: {o['est_area_m2']}m² | "
            f"OCR: {o['ocr_text'] or '—'} | {o['description_pt'] or ''}"
        )
        pt = ET.SubElement(pm, "Point")
        ET.SubElement(pt, "coordinates").text = f"{o['lon']},{o['lat']},0"
    kml_path = out_dir / f"{prefix}.kml"
    ET.ElementTree(kml).write(kml_path, encoding="utf-8", xml_declaration=True)

    csv_path = out_dir / f"{prefix}.csv"
    fieldnames = [
        "occ_code", "km_offset_m", "lat", "lon", "category_group", "category_dnit",
        "subcategory_code", "severity", "confidence", "distance_m",
        "est_width_m", "est_length_m", "est_area_m2", "ocr_text",
        "sign_condition", "frame_filename", "view_type", "description_pt",
    ]
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for o in data["occurrences"]:
            writer.writerow({k: o.get(k) for k in fieldnames})

    return {"geojson": geojson_path, "kml": kml_path, "csv": csv_path}


def html_to_pdf(html_path: Path, pdf_path: Path) -> Path | None:
    try:
        from weasyprint import HTML

        HTML(filename=str(html_path)).write_pdf(str(pdf_path))
        return pdf_path
    except Exception as exc:
        print(f"[Stage 7][AVISO] Falha ao gerar PDF via WeasyPrint ({exc}).")
        return None


def run_stage7(
    inspection_name: str | None = None,
    inspection_id: str | None = None,
    llm_base_url: str = "http://127.0.0.1:8001",
    llm_model: str = "Qwen/Qwen3-VL-8B-Instruct-FP8",
    database_url: str | None = None,
) -> dict[str, Any]:
    settings = PipelineSettings()
    db_url = database_url or settings.database_url

    data = fetch_deterministic_data(db_url, inspection_name=inspection_name, inspection_id=inspection_id)
    insp = data["inspection"]
    reports_dir = settings.data_dir / "reports" / insp["name"]
    charts_dir = reports_dir / "charts"
    reports_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    prefix = f"relatorio_dnit_tcu_{insp['name']}_{stamp}"

    print("[Stage 7 v2] Gerando 4 gráficos analíticos em 220 DPI (ICM/IP/IC, Mapa Unifilar, Distribuição, Classes)...")
    chart_paths = generate_charts(data, charts_dir, prefix)

    print(f"[Stage 7 v2] Redigindo parecer técnico DNIT/TCU com {llm_model}...")
    md_body = generate_llm_narrative(data, base_url=llm_base_url, model_name=llm_model)

    html_str = build_html_report(data, md_body, chart_paths)
    html_path = reports_dir / f"{prefix}.html"
    html_path.write_text(html_str, encoding="utf-8")

    pdf_path = html_to_pdf(html_path, reports_dir / f"{prefix}.pdf")
    gis_paths = export_gis_and_csv(data, reports_dir, prefix)

    # Caminhos relativos em /media/... para exibição direta dos 4 gráficos no Frontend Mac Mini M4!
    charts_media = {
        k: f"/media/{p.resolve().relative_to(settings.data_dir.resolve()).as_posix()}"
        for k, p in chart_paths.items()
    }
    summary_json = {
        "inspection": insp,
        "km_ref_label": data["km_ref_label"],
        "evidence_hash": data["evidence_hash"],
        "kpis": data["kpis"],
        "audit_findings": data["audit_findings"],
        "worst_segments_100m": data["worst_segments_100m"],
        "charts": charts_media,
    }

    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO reports (
                    inspection_id, model_used, summary_json, markdown_body,
                    pdf_path, html_path, geojson_path, kml_path, csv_path
                )
                VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s)
                RETURNING id::text
                """,
                (
                    insp["id"],
                    llm_model,
                    json.dumps(summary_json, ensure_ascii=False),
                    md_body,
                    str(pdf_path.resolve()) if pdf_path else None,
                    str(html_path.resolve()),
                    str(gis_paths["geojson"].resolve()),
                    str(gis_paths["kml"].resolve()),
                    str(gis_paths["csv"].resolve()),
                ),
            )
            report_id = cur.fetchone()[0]
            cur.execute("UPDATE inspections SET status = 'completed', updated_at = NOW() WHERE id = %s", (insp["id"],))
        conn.commit()

    print(
        f"[Stage 7 v2] Relatório editorial salvo! report_id={report_id}\n"
        f"  PDF:     {pdf_path}\n"
        f"  HTML:    {html_path}\n"
        f"  Charts:  {list(charts_media.values())}"
    )
    return {
        "report_id": report_id,
        "html_path": str(html_path),
        "pdf_path": str(pdf_path) if pdf_path else None,
        "charts": charts_media,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Estágio 7 v2 — Relatório Editorial DNIT/TCU com Gráficos")
    parser.add_argument("--name", type=str, default=None)
    parser.add_argument("--inspection-id", type=str, default=None)
    parser.add_argument("--llm-url", type=str, default="http://127.0.0.1:8001")
    parser.add_argument("--model", type=str, default="Qwen/Qwen3-VL-8B-Instruct-FP8")
    parser.add_argument("--database-url", type=str, default=None)
    args = parser.parse_args()
    run_stage7(args.name, args.inspection_id, args.llm_url, args.model, args.database_url)


if __name__ == "__main__":
    main()
