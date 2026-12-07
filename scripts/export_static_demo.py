"""
Exporta todos os dados da API local (PostGIS + Qdrant + mídia) para um pacote 100% estático
pronto para GitHub Pages + embed via <iframe>.

Otimiza imagens 360° (4096x2048 JPEG Q80) e vistas retilíneas (JPEG Q78) para manter o
pacote leve (~35-45 MB) e rápido no navegador, preservando:
  - Mapa interativo (segmentos 100 m + ocorrências GeoJSON)
  - Street View 360° (37 panoramas) + 6 vistas retilíneas por ponto
  - Busca textual PT-BR/OCR client-side + vizinhos reais SigLIP 2 pré-calculados do Qdrant
  - Relatório editorial DNIT/TCU completo + 4 gráficos 220 DPI + downloads HTML/GeoJSON/KML/CSV
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_OUT_DIR = ROOT_DIR / "frontend" / "public" / "demo-data"
DATA_DIR = ROOT_DIR / "data"


def _optimize_image(src: Path, dst: Path, max_w: int, quality: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        rgb = img.convert("RGB")
        if rgb.width > max_w:
            new_h = max(1, int(round(rgb.height * (max_w / rgb.width))))
            rgb = rgb.resize((max_w, new_h), Image.Resampling.LANCZOS)
        rgb.save(dst, format="JPEG", quality=quality, optimize=True, progressive=True)


def _copy_raw(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _resolve_media_src(media_url: str) -> Path | None:
    if not media_url or not media_url.startswith("/media/"):
        return None
    rel = media_url[len("/media/") :]
    p = DATA_DIR / rel
    return p if p.exists() else None


class MediaCollector:
    def __init__(self, out_dir: Path) -> None:
        self.out_dir = out_dir
        self.exported: dict[str, str] = {}

    def register(self, media_url: str | None, kind: str = "view") -> str | None:
        if not media_url:
            return None
        if media_url in self.exported:
            return self.exported[media_url]
        src = _resolve_media_src(media_url)
        if src is None:
            return None

        rel = media_url[len("/media/") :]
        dst_rel = Path("demo-data") / "media" / rel
        dst_abs = self.out_dir / "media" / rel

        suffix = src.suffix.lower()
        if suffix in (".jpg", ".jpeg"):
            if kind == "pano360":
                _optimize_image(src, dst_abs, max_w=4096, quality=80)
            elif kind == "view":
                _optimize_image(src, dst_abs, max_w=1280, quality=78)
            else:
                _optimize_image(src, dst_abs, max_w=1280, quality=84)
        else:
            _copy_raw(src, dst_abs)

        rel_str = dst_rel.as_posix()
        self.exported[media_url] = rel_str
        return rel_str


def _rewrite_urls_in_item(item: dict[str, Any], mc: MediaCollector) -> dict[str, Any]:
    out = dict(item)
    if "raw_360_url" in out:
        out["raw_360_url"] = mc.register(out.get("raw_360_url"), kind="pano360")
    if "front_url" in out:
        out["front_url"] = mc.register(out.get("front_url"), kind="view")
    if "image_url" in out:
        out["image_url"] = mc.register(out.get("image_url"), kind="view")
    if "crop_url" in out:
        out["crop_url"] = mc.register(out.get("crop_url"), kind="occ")
    if "annotated_url" in out:
        out["annotated_url"] = mc.register(out.get("annotated_url"), kind="occ")
    return out


def export_static_demo(api_url: str, out_dir: Path) -> None:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    mc = MediaCollector(out_dir)

    with httpx.Client(base_url=api_url, timeout=60.0) as client:
        health = client.get("/health").json()
        print(f"[Export] API health: {health}")

        inspections_resp = client.get("/api/inspections").json()
        inspections = inspections_resp.get("items", [])
        if not inspections:
            raise RuntimeError("Nenhuma inspeção encontrada na API local!")

        segments_by_insp: dict[str, Any] = {}
        occurrences_by_insp: dict[str, Any] = {}
        frames_by_insp: dict[str, Any] = {}
        frames_detail: dict[str, Any] = {}
        occurrences_detail: dict[str, Any] = {}
        reports_detail: dict[str, Any] = {}
        similar_neighbors: dict[str, dict[str, list[dict[str, Any]]]] = {
            "occurrences": {},
            "frames": {},
        }

        for insp in inspections:
            iid = insp["id"]
            print(f"[Export] Exportando inspeção {insp['name']} ({iid})...")

            # 1. Segmentos 100 m
            segs = client.get(f"/api/inspections/{iid}/map/segments?scale=100").json()
            segments_by_insp[iid] = segs

            # 2. Ocorrências GeoJSON
            occs_fc = client.get(f"/api/inspections/{iid}/map/occurrences").json()
            for feat in occs_fc.get("features", []):
                feat["properties"] = _rewrite_urls_in_item(feat["properties"], mc)
            occurrences_by_insp[iid] = occs_fc

            # 3. Lista de frames + detalhes de cada frame
            frs_resp = client.get(f"/api/inspections/{iid}/frames").json()
            frs_items = [_rewrite_urls_in_item(f, mc) for f in frs_resp.get("items", [])]
            frames_by_insp[iid] = {"items": frs_items}

            for f in frs_items:
                fid = f["id"]
                fd = client.get(f"/api/frames/{fid}").json()
                fd = _rewrite_urls_in_item(fd, mc)
                fd["views"] = [_rewrite_urls_in_item(v, mc) for v in fd.get("views", [])]
                fd["occurrences"] = [_rewrite_urls_in_item(o, mc) for o in fd.get("occurrences", [])]
                frames_detail[fid] = fd

                # Vizinhos reais SigLIP 2 para o frame
                try:
                    sim_f = client.post(
                        "/api/search/similar",
                        json={"point_id": fid, "collection": "frames", "limit": 12, "inspection_id": iid},
                    ).json()
                    similar_neighbors["frames"][fid] = [
                        _rewrite_urls_in_item(h, mc) for h in sim_f.get("items", [])
                    ]
                except Exception as exc:
                    print(f"[AVISO] Falha ao exportar vizinhos do frame {fid}: {exc}")

            # 4. Detalhes de cada ocorrência + vizinhos reais SigLIP 2
            for feat in occs_fc.get("features", []):
                oid = feat["properties"]["id"]
                od = client.get(f"/api/occurrences/{oid}").json()
                od = _rewrite_urls_in_item(od, mc)
                occurrences_detail[oid] = od

                try:
                    sim_o = client.post(
                        "/api/search/similar",
                        json={"point_id": oid, "collection": "occurrences", "limit": 12, "inspection_id": iid},
                    ).json()
                    similar_neighbors["occurrences"][oid] = [
                        _rewrite_urls_in_item(h, mc) for h in sim_o.get("items", [])
                    ]
                except Exception as exc:
                    print(f"[AVISO] Falha ao exportar vizinhos da ocorrência {oid}: {exc}")

            # 5. Relatório DNIT/TCU + gráficos + artefatos baixáveis
            rid = insp.get("latest_report_id")
            if rid:
                rep = client.get(f"/api/reports/{rid}").json()
                charts = (rep.get("summary_json") or {}).get("charts") or {}
                new_charts = {}
                for k, url in charts.items():
                    new_charts[k] = mc.register(url, kind="chart")
                if "summary_json" in rep and rep["summary_json"]:
                    rep["summary_json"]["charts"] = new_charts

                new_downloads: dict[str, str] = {}
                for fmt, dl_url in (rep.get("downloads") or {}).items():
                    r_dl = client.get(dl_url)
                    if r_dl.status_code == 200:
                        ext = fmt
                        fname = f"relatorio_dnit_tcu_{insp['name']}.{ext}"
                        dst = out_dir / "reports" / fname
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(r_dl.content)
                        new_downloads[fmt] = f"demo-data/reports/{quote(fname)}"
                rep["downloads"] = new_downloads
                reports_detail[rid] = rep

    # Salva todos os JSONs estáticos
    def _dump(name: str, obj: Any) -> None:
        (out_dir / name).write_text(
            json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

    _dump("inspections.json", {"items": inspections})
    _dump("segments_100.json", segments_by_insp)
    _dump("occurrences.json", occurrences_by_insp)
    _dump("frames.json", frames_by_insp)
    _dump("frames_detail.json", frames_detail)
    _dump("occurrences_detail.json", occurrences_detail)
    _dump("reports.json", reports_detail)
    _dump("similar_neighbors.json", similar_neighbors)

    total_bytes = sum(p.stat().st_size for p in out_dir.rglob("*") if p.is_file())
    print(
        f"[Export] Concluído em {out_dir}\n"
        f"  Inspeções: {len(inspections)} | Frames: {len(frames_detail)} | "
        f"Ocorrências: {len(occurrences_detail)} | Relatórios: {len(reports_detail)}\n"
        f"  Mídias exportadas: {len(mc.exported)} | Tamanho total: {total_bytes / (1024 * 1024):.1f} MB"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Exporta pacote estático completo para GitHub Pages")
    parser.add_argument("--api-url", default=DEFAULT_API_URL)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args()
    export_static_demo(args.api_url, args.out_dir)


if __name__ == "__main__":
    main()

