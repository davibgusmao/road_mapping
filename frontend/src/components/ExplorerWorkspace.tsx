import { useEffect, useState } from 'react';
import { ChevronLeft, ChevronRight, Compass, Gauge, MapPin } from 'lucide-react';
import { api, mediaUrl } from '../api';
import type { FrameDetail, FrameListItem } from '../types';
import { Panorama360 } from './Panorama360';

interface ExplorerWorkspaceProps {
  frames: FrameListItem[];
  onOpenOnMap: (target: { occurrenceId?: string; frameId?: string }) => void;
}

export function ExplorerWorkspace({ frames, onOpenOnMap }: ExplorerWorkspaceProps) {
  const [idx, setIdx] = useState(9); // começa próximo ao GSAD1030 (com placa/defeito)
  const [detail, setDetail] = useState<FrameDetail | null>(null);
  const [viewMode, setViewMode] = useState<'360' | 'quad'>('360');
  const [loading, setLoading] = useState(false);

  const safeIdx = Math.min(Math.max(0, idx), Math.max(0, frames.length - 1));
  const current = frames[safeIdx];

  useEffect(() => {
    if (!current) return;
    setLoading(true);
    api
      .getFrameDetail(current.id)
      .then(setDetail)
      .finally(() => setLoading(false));
  }, [current?.id]);

  // Navegação por setas do teclado
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'ArrowRight') setIdx((i) => Math.min(frames.length - 1, i + 1));
      if (e.key === 'ArrowLeft') setIdx((i) => Math.max(0, i - 1));
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [frames.length]);

  if (!current) {
    return <div className="p-8 text-center text-slate-400">Nenhum frame carregado.</div>;
  }

  return (
    <div className="mx-auto flex h-full max-w-7xl flex-col gap-4 overflow-hidden p-5">
      {/* Barra de controle sequencial */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-slate-900 px-4 py-3">
        <div className="flex items-center gap-2">
          <button
            onClick={() => setIdx((i) => Math.max(0, i - 1))}
            disabled={safeIdx === 0}
            className="rounded-lg border border-slate-700 bg-slate-800 p-2 text-white hover:bg-slate-700 disabled:opacity-40"
          >
            <ChevronLeft className="h-4 w-4" />
          </button>
          <div className="min-w-[170px] text-center">
            <div className="text-sm font-bold text-white">{current.filename}</div>
            <div className="text-[11px] text-slate-400">
              Ponto {safeIdx + 1} / {frames.length} · KM {(current.km_offset_m / 1000).toFixed(3)}
            </div>
          </div>
          <button
            onClick={() => setIdx((i) => Math.min(frames.length - 1, i + 1))}
            disabled={safeIdx >= frames.length - 1}
            className="rounded-lg border border-slate-700 bg-slate-800 p-2 text-white hover:bg-slate-700 disabled:opacity-40"
          >
            <ChevronRight className="h-4 w-4" />
          </button>
        </div>

        <input
          type="range"
          min={0}
          max={Math.max(0, frames.length - 1)}
          value={safeIdx}
          onChange={(e) => setIdx(Number(e.target.value))}
          className="flex-1 min-w-[200px] accent-blue-500"
        />

        <div className="flex items-center gap-2 text-xs">
          <button
            onClick={() => setViewMode('360')}
            className={`rounded-lg px-3 py-1.5 font-medium ${
              viewMode === '360' ? 'bg-blue-600 text-white' : 'bg-slate-800 text-slate-300'
            }`}
          >
            Esfera 360°
          </button>
          <button
            onClick={() => setViewMode('quad')}
            className={`rounded-lg px-3 py-1.5 font-medium ${
              viewMode === 'quad' ? 'bg-blue-600 text-white' : 'bg-slate-800 text-slate-300'
            }`}
          >
            6 Vistas (360° Total)
          </button>
          <button
            onClick={() => onOpenOnMap({ frameId: current.id })}
            className="flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-slate-200 hover:bg-slate-700"
          >
            <MapPin className="h-3.5 w-3.5 text-emerald-400" /> Mapa
          </button>
        </div>
      </div>

      {/* Área principal: Visualizador + Painel de Análise VLM */}
      <div className="grid flex-1 grid-cols-1 gap-4 overflow-hidden lg:grid-cols-3">
        <div className="lg:col-span-2 flex flex-col overflow-hidden">
          {loading || !detail ? (
            <div className="flex h-full items-center justify-center rounded-2xl border border-slate-800 bg-slate-900 text-sm text-slate-400">
              Carregando imagens do servidor...
            </div>
          ) : viewMode === '360' && detail.raw_360_url ? (
            <Panorama360
              src={mediaUrl(detail.raw_360_url)}
              caption={`${detail.filename} · KM ${(detail.km_offset_m / 1000).toFixed(3)} · ${detail.speed_kmh} km/h`}
              heightClass="h-full min-h-[420px]"
            />
          ) : (
            <div className="grid h-full grid-cols-2 gap-3 overflow-y-auto xl:grid-cols-3">
              {(['front', 'right', 'side_right', 'left', 'side_left', 'rear'] as const).map((vt) => {
                const v = detail.views.find((x) => x.view_type === vt);
                const lbl =
                  vt === 'front'
                    ? 'Frontal (0°)'
                    : vt === 'right'
                    ? 'Direita (+40°)'
                    : vt === 'side_right'
                    ? 'Lateral Dir (+105°)'
                    : vt === 'left'
                    ? 'Esquerda (-40°)'
                    : vt === 'side_left'
                    ? 'Lateral Esq (-105°)'
                    : 'Traseira (180°)';
                return (
                  <div
                    key={vt}
                    className="flex flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-900"
                  >
                    <div className="bg-slate-950 px-3 py-1.5 text-xs font-semibold text-slate-300 flex justify-between">
                      <span>{lbl}</span>
                      <span className="text-slate-500">nitidez {v?.lens_blur_score ?? '—'}</span>
                    </div>
                    {v?.image_url && (
                      <img
                        src={mediaUrl(v.image_url)}
                        alt={lbl}
                        className="w-full flex-1 object-cover bg-black"
                      />
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Painel direito: Telemetria + Análise Textual Completa */}
        <div className="flex flex-col gap-3 overflow-y-auto rounded-2xl border border-slate-800 bg-slate-900 p-4 text-xs">
          <div className="grid grid-cols-2 gap-2">
            <div className="rounded-xl border border-slate-800 bg-slate-950 p-2.5">
              <div className="flex items-center gap-1 text-[10px] uppercase text-slate-400">
                <Gauge className="h-3 w-3" /> Velocidade
              </div>
              <div className="mt-1 text-base font-bold text-white">{current.speed_kmh} km/h</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-950 p-2.5">
              <div className="flex items-center gap-1 text-[10px] uppercase text-slate-400">
                <Compass className="h-3 w-3" /> Azimute
              </div>
              <div className="mt-1 text-base font-bold text-white">{current.heading_deg}°</div>
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-950 p-3 space-y-1">
            <div className="text-[10px] uppercase text-slate-400">Coordenadas GPS</div>
            <div className="font-mono text-slate-200">
              {current.lat.toFixed(6)}, {current.lon.toFixed(6)}
            </div>
            {detail?.weather_flags && (
              <div className="pt-1.5 flex flex-wrap gap-1.5">
                <span className="rounded bg-sky-500/15 px-2 py-0.5 text-sky-300">
                  Tempo: {String(detail.weather_flags.tempo || 'n/d')}
                </span>
                <span className="rounded bg-blue-500/15 px-2 py-0.5 text-blue-300">
                  Pista: {detail.weather_flags.pista_molhada ? 'Molhada' : 'Seca'}
                </span>
                <span className="rounded bg-amber-500/15 px-2 py-0.5 text-amber-300">
                  Gotas: {String(detail.weather_flags.gotas_na_lente || 'n/d')}
                </span>
              </div>
            )}
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-950 p-3 space-y-1.5">
            <div className="font-semibold text-blue-300">Análise Textual da Imagem (Qwen3-VL-8B)</div>
            <p className="text-slate-200 leading-relaxed">
              {detail?.vlm_summary_pt || current.vlm_summary_pt || 'Sem análise disponível.'}
            </p>
          </div>

          {detail && detail.occurrences.length > 0 && (
            <div className="space-y-2">
              <div className="font-semibold text-white">
                Ocorrências Auditadas neste Ponto ({detail.occurrences.length})
              </div>
              {detail.occurrences.map((o) => (
                <button
                  key={o.id}
                  onClick={() => onOpenOnMap({ occurrenceId: o.id })}
                  className="flex w-full items-center gap-2.5 rounded-xl border border-slate-800 bg-slate-950 p-2 text-left hover:border-blue-500"
                >
                  {o.crop_url && (
                    <img src={mediaUrl(o.crop_url)} alt={o.occ_code} className="h-12 w-14 rounded object-cover" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="font-bold text-white">
                      {o.occ_code} · {o.category_dnit}
                    </div>
                    <div className="truncate text-slate-400">
                      {o.ocr_text ? `OCR: ${o.ocr_text}` : o.description_pt}
                    </div>
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
