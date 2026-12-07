"""
Benchmark comparativo de VLMs em frames reais de rodovias brasileiras (padrão DNIT / TCU).

Conecta-se a um servidor OpenAI-compatible local (ex.: `vllm serve` rodando na RTX 4070 Ti SUPER),
envia vistas retilíneas geradas pelo Estágio 1, valida saída JSON estruturada, mede latência
e salva resultados comparativos para escolhermos o VLM oficial do pipeline.
"""

from __future__ import annotations

import argparse
import base64
import json
import time
from pathlib import Path
from typing import Any

import httpx

SYSTEM_PROMPT_DNIT = """Você é um engenheiro rodoviário brasileiro executando Levantamento Visual Contínuo (LVC - DNIT 008/2003-PRO / DNIT 005/2003-TER / CONTRAN) para auditoria técnica.
Você receberá imagens retilíneas (vista frontal e vista lateral direita) de um ponto de uma rodovia brasileira.

REGRAS ESTRITAS DE FIDELIDADE VISUAL:
1. Descreva SOMENTE o que você vê diretamente nas imagens enviadas. NUNCA invente placas, objetos, defensas ou defeitos que não estejam claramente visíveis.
2. Se não houver defeitos no pavimento visíveis, retorne "defeitos": []. Se não houver placas visíveis, retorne "sinalizacao_vertical": []. Se não houver objetos caídos na pista, retorne "objetos_na_pista": [].
3. IGNORE gotas de chuva desfocadas na lente da câmera e reflexos brilhantes no asfalto molhado.
4. Observe atentamente o asfalto nas duas faixas (esquerda e direita) em busca de remendos escuros, trincas, desgaste ou panelas/buracos reais.
5. Observe atentamente o acostamento direito e o fundo da pista em busca de placas reais (velocidade, advertência, indicação). Se uma placa estiver muito distante para ler o texto, coloque "texto_ocr": null.
6. Responda APENAS com um JSON válido, em português do Brasil, seguindo exatamente estas chaves:
{
  "condicao_climatica": {
    "tempo": string,
    "pista_molhada": boolean,
    "gotas_na_lente": "nenhuma" | "leve" | "moderada" | "severa",
    "visibilidade": "boa" | "regular" | "reduzida"
  },
  "pavimento": {
    "estado_geral": "bom" | "regular" | "ruim" | "pessimo",
    "defeitos": [
      {
        "tipo_dnit": string,
        "severidade": "baixa" | "media" | "alta" | "critica",
        "posicao": string,
        "descricao": string
      }
    ]
  },
  "sinalizacao_horizontal": {
    "estado_faixas": "nitida" | "desgastada" | "apagada" | "inexistente",
    "observacao": string
  },
  "sinalizacao_vertical": [
    {
      "texto_ocr": string | null,
      "codigo_ctb": string,
      "estado_fisico": string,
      "lado": "direita" | "esquerda" | "aerea",
      "descricao": string
    }
  ],
  "infraestrutura_lateral": {
    "acostamento": string,
    "meio_fio_drenagem": string,
    "defensa_metalica": "presente_integra" | "presente_danificada" | "ausente",
    "vegetacao_faixa_dominio": string
  },
  "objetos_na_pista": [
    {
      "tipo": string,
      "risco": "baixo" | "medio" | "alto" | "critico",
      "descricao": string
    }
  ],
  "resumo_tecnico_pt": string
}"""


def encode_image_b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def extract_json(text: str) -> tuple[dict[str, Any] | None, str | None]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        return json.loads(cleaned), None
    except json.JSONDecodeError as e:
        return None, str(e)


def run_benchmark(
    manifest_path: Path,
    base_url: str,
    model_name: str,
    frame_indices: list[int],
    output_path: Path,
    views_to_send: list[str],
    api_key: str = "EMPTY",
) -> dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    frames = manifest["frames"]

    results = []
    client = httpx.Client(base_url=base_url, timeout=180.0)
    headers = {"Authorization": f"Bearer {api_key}"}

    for idx in frame_indices:
        if idx >= len(frames):
            continue
        fr = frames[idx]
        view_map = {v["view_type"]: Path(v["image_path"]) for v in fr["views"]}

        content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"Ponto {fr['filename']} | KM relativo: {fr['km_offset_m'] / 1000:.3f} km | "
                    f"Velocidade: {fr['speed_kmh']} km/h. "
                    f"Vistas anexadas nesta ordem: {', '.join(views_to_send)}. "
                    "Produza a análise técnica DNIT/TCU em JSON."
                ),
            }
        ]
        used_views = []
        for vname in views_to_send:
            vpath = view_map.get(vname)
            if vpath and vpath.exists():
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{encode_image_b64(vpath)}"
                        },
                    }
                )
                used_views.append(vname)

        t0 = time.perf_counter()
        resp = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": model_name,
                "temperature": 0.1,
                "max_tokens": 1200,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT_DNIT},
                    {"role": "user", "content": content},
                ],
            },
        )
        elapsed = round(time.perf_counter() - t0, 2)
        resp.raise_for_status()
        payload = resp.json()
        raw_text = payload["choices"][0]["message"]["content"]
        parsed, parse_err = extract_json(raw_text)

        entry = {
            "seq_index": idx,
            "filename": fr["filename"],
            "km_offset_m": fr["km_offset_m"],
            "views_sent": used_views,
            "latency_sec": elapsed,
            "usage": payload.get("usage"),
            "json_valid": parsed is not None,
            "parse_error": parse_err,
            "parsed": parsed,
            "raw_text": raw_text if parsed is None else None,
        }
        results.append(entry)
        print(
            f"[{model_name}] frame={fr['filename']} latency={elapsed}s "
            f"json_valid={entry['json_valid']} "
            f"defeitos={len(parsed.get('pavimento', {}).get('defeitos', [])) if parsed else 'ERR'} "
            f"placas={len(parsed.get('sinalizacao_vertical', [])) if parsed else 'ERR'}"
        )

    valid_count = sum(1 for r in results if r["json_valid"])
    avg_lat = round(sum(r["latency_sec"] for r in results) / max(1, len(results)), 2)

    report = {
        "model": model_name,
        "base_url": base_url,
        "views_sent": views_to_send,
        "frames_tested": len(results),
        "json_valid_count": valid_count,
        "avg_latency_sec": avg_lat,
        "results": results,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[Benchmark] Salvo em {output_path} | JSON válidos: {valid_count}/{len(results)} | Média: {avg_lat}s/frame")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark de VLM em frames reais DNIT/TCU")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--base-url", type=str, default="http://127.0.0.1:8001")
    parser.add_argument("--model", type=str, required=True)
    parser.add_argument("--indices", type=str, default="0,9,19,27,34", help="Índices separados por vírgula")
    parser.add_argument("--views", type=str, default="front,right", help="Vistas enviadas por frame")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    indices = [int(x.strip()) for x in args.indices.split(",") if x.strip()]
    views = [x.strip() for x in args.views.split(",") if x.strip()]
    run_benchmark(
        manifest_path=args.manifest,
        base_url=args.base_url,
        model_name=args.model,
        frame_indices=indices,
        output_path=args.output,
        views_to_send=views,
    )


if __name__ == "__main__":
    main()
