import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  BarChart3,
  Download,
  FileSpreadsheet,
  FileText,
  Globe,
  MapPin,
  ShieldCheck,
} from 'lucide-react';
import { api, assetUrl, mediaUrl } from '../api';
import type { InspectionSummary, OccurrenceFeature, ReportDetail, SegmentFeature } from '../types';
import { isUnreadableSign } from './MapWorkspace';

interface ReportWorkspaceProps {
  inspection: InspectionSummary;
  segments: SegmentFeature[];
  occurrences: OccurrenceFeature[];
  onOpenOnMap: (target: { occurrenceId?: string; frameId?: string }) => void;
}

function renderMarkdownBlocks(md: string) {
  return md.split('\n').map((raw, i) => {
    const line = raw.trim();
    if (!line) return <div key={i} className="h-2" />;
    if (line.startsWith('## ')) {
      return (
        <h3
          key={i}
          className="mt-5 mb-2 border-l-4 border-blue-500 pl-3 text-base font-bold text-white"
        >
          {line.slice(3)}
        </h3>
      );
    }
    if (line.startsWith('### ')) {
      return (
        <h4 key={i} className="mt-3 mb-1 text-sm font-semibold text-blue-300">
          {line.slice(4)}
        </h4>
      );
    }
    if (line.startsWith('- ') || line.startsWith('* ')) {
      return (
        <li key={i} className="ml-5 list-disc text-sm text-slate-300 leading-relaxed">
          {line.slice(2).replace(/\*\*/g, '')}
        </li>
      );
    }
    return (
      <p key={i} className="text-sm text-slate-300 leading-relaxed">
        {line.replace(/\*\*/g, '')}
      </p>
    );
  });
}

export function ReportWorkspace({
  inspection,
  segments,
  occurrences,
  onOpenOnMap,
}: ReportWorkspaceProps) {
  const [report, setReport] = useState<ReportDetail | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!inspection.latest_report_id) return;
    setLoading(true);
    api
      .getReport(inspection.latest_report_id)
      .then(setReport)
      .finally(() => setLoading(false));
  }, [inspection.latest_report_id]);

  const kpis = (report?.summary_json?.kpis || {}) as Record<string, number | string | undefined>;
  const charts = report?.summary_json?.charts;
  const findings = report?.summary_json?.audit_findings || [];

  return (
    <div className="mx-auto h-full max-w-6xl overflow-y-auto p-5 space-y-6">
      {/* Cabeçalho Institucional + Exportações */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-xl space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-3.5">
            <div className="hidden sm:flex h-11 shrink-0 items-center rounded-xl bg-white px-3 py-1.5 shadow-sm ring-1 ring-white/15">
              <img
                src={assetUrl('/logo-hex360.png')}
                alt="HEX360"
                className="h-7 w-auto object-contain select-none"
              />
            </div>
            <div>
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-blue-400">
                <ShieldCheck className="h-4 w-4" />
                Relatório Técnico Editorial · LVC-AI / ICM-AI (DNIT / TCU)
              </div>
              <h2 className="mt-1 text-xl font-bold text-white">
                {inspection.highway_code || 'Rodovia'} — {inspection.name}
              </h2>
              <p className="text-xs text-slate-400 mt-1">
                {report?.summary_json?.km_ref_label || `${(inspection.total_length_m / 1000).toFixed(2)} km`} ·{' '}
                {inspection.frame_count} esferas 360° ·{' '}
                {report?.summary_json?.evidence_hash && (
                  <span>
                    SHA-256 Evidências: <code className="text-slate-300">{report.summary_json.evidence_hash}</code>
                  </span>
                )}
              </p>
            </div>
          </div>

          {report && (
            <div className="flex flex-wrap gap-2">
              {report.downloads.pdf && (
                <a
                  href={mediaUrl(report.downloads.pdf)}
                  target="_blank"
                  rel="noreferrer"
                  className="flex items-center gap-1.5 rounded-xl bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-500 shadow"
                >
                  <Download className="h-3.5 w-3.5" /> Baixar PDF Editorial
                </a>
              )}
              {report.downloads.html && (
                <a
                  href={mediaUrl(report.downloads.html)}
                  target="_blank"
                  rel="noreferrer"
                  className="flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700"
                >
                  <FileText className="h-3.5 w-3.5" /> HTML
                </a>
              )}
              {report.downloads.geojson && (
                <a
                  href={mediaUrl(report.downloads.geojson)}
                  download
                  className="flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700"
                >
                  <Globe className="h-3.5 w-3.5 text-emerald-400" /> GeoJSON
                </a>
              )}
              {report.downloads.kml && (
                <a
                  href={mediaUrl(report.downloads.kml)}
                  download
                  className="flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700"
                >
                  <Globe className="h-3.5 w-3.5 text-sky-400" /> KML
                </a>
              )}
              {report.downloads.csv && (
                <a
                  href={mediaUrl(report.downloads.csv)}
                  download
                  className="flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700"
                >
                  <FileSpreadsheet className="h-3.5 w-3.5 text-amber-400" /> CSV
                </a>
              )}
            </div>
          )}
        </div>

        {/* KPIs DNIT: ICM-AI, IP (70%), IC (30%), ICPF/IES */}
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
          <div className="rounded-xl border border-emerald-500/30 bg-slate-950 p-3">
            <div className="text-[10px] uppercase text-slate-400">ICM-AI Médio (100m)</div>
            <div className="text-2xl font-bold text-emerald-400">
              {kpis.avg_icm_100m ?? inspection.avg_condition_index ?? '—'}
              <span className="text-xs text-slate-500">/100</span>
            </div>
            <div className="text-[11px] text-slate-400 mt-0.5">
              {String(kpis.overall_concept || 'Bom')} · IES {String(kpis.overall_ies_code || 'B')}
            </div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-950 p-3">
            <div className="text-[10px] uppercase text-slate-400">IP — Pavimento (70%)</div>
            <div className="text-2xl font-bold text-blue-400">{kpis.avg_ip_100m ?? '—'}</div>
            <div className="text-[11px] text-slate-400 mt-0.5">
              ICPF est.: {kpis.overall_icpf_est ?? '—'}/5,0
            </div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-950 p-3">
            <div className="text-[10px] uppercase text-slate-400">IC — Conservação (30%)</div>
            <div className="text-2xl font-bold text-amber-400">{kpis.avg_ic_100m ?? '—'}</div>
            <div className="text-[11px] text-slate-400 mt-0.5">
              {kpis.signs_unreadable_count ?? 0} placas ilegíveis
            </div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-950 p-3">
            <div className="text-[10px] uppercase text-slate-400">Ocorrências Auditadas</div>
            <div className="text-2xl font-bold text-white">{inspection.occurrence_count}</div>
            <div className="text-[11px] text-slate-400 mt-0.5">
              {kpis.pavement_defects_count ?? 0} pav. · {kpis.vertical_signs_count ?? 0} placas
            </div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-950 p-3">
            <div className="text-[10px] uppercase text-slate-400">Pista Molhada</div>
            <div className="text-2xl font-bold text-sky-400">
              {inspection.weather_summary?.wet_road_pct ?? 0}%
            </div>
            <div className="text-[11px] text-slate-400 mt-0.5 capitalize">
              {inspection.weather_summary?.dominant_weather || 'nublado'}
            </div>
          </div>
        </div>
      </div>

      {/* Painel de 4 Gráficos Analíticos (mesmos gráficos 220 DPI do PDF!) */}
      {charts && (
        <div className="rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-xl space-y-4">
          <h3 className="text-base font-bold text-white flex items-center gap-2">
            <BarChart3 className="h-4 w-4 text-blue-400" />
            Gráficos Analíticos e Perfil Longitudinal (ICM-AI / DNIT)
          </h3>
          {charts.longitudinal && (
            <div className="overflow-hidden rounded-xl border border-slate-700 bg-white p-2">
              <img src={mediaUrl(charts.longitudinal)} alt="Perfil Longitudinal ICM-AI" className="w-full" />
            </div>
          )}
          {charts.map && (
            <div className="overflow-hidden rounded-xl border border-slate-700 bg-white p-2">
              <img src={mediaUrl(charts.map)} alt="Diagrama Unifilar Georreferenciado" className="w-full" />
            </div>
          )}
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {charts.distribution && (
              <div className="overflow-hidden rounded-xl border border-slate-700 bg-white p-2">
                <img src={mediaUrl(charts.distribution)} alt="Distribuição DNIT" className="w-full" />
              </div>
            )}
            {charts.pathology && (
              <div className="overflow-hidden rounded-xl border border-slate-700 bg-white p-2">
                <img src={mediaUrl(charts.pathology)} alt="Classes DNIT/CONTRAN" className="w-full" />
              </div>
            )}
          </div>
        </div>
      )}

      {/* Matriz de Achados de Auditoria (Padrão NAT/TCU) */}
      {findings.length > 0 && (
        <div className="rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-xl">
          <h3 className="mb-3 text-base font-bold text-white">
            Matriz de Achados de Auditoria (Padrão NAT / TCU)
          </h3>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-700 text-slate-400">
                  <th className="py-2 pr-3">ID</th>
                  <th className="py-2 pr-3">Achado &amp; Evidências</th>
                  <th className="py-2 pr-3">Critério Normativo</th>
                  <th className="py-2 pr-3">Efeito / Risco</th>
                  <th className="py-2">Encaminhamento</th>
                </tr>
              </thead>
              <tbody>
                {findings.map((f) => (
                  <tr key={f.id} className="border-b border-slate-800/70 align-top text-slate-200">
                    <td className="py-2.5 pr-3 font-mono font-bold text-blue-300">{f.id}</td>
                    <td className="py-2.5 pr-3">
                      <div className="font-semibold text-white">{f.title}</div>
                      <div className="mt-1 text-[11px] text-slate-400">{f.evidence}</div>
                    </td>
                    <td className="py-2.5 pr-3 text-slate-300">{f.criteria}</td>
                    <td className="py-2.5 pr-3 text-slate-300">{f.risk}</td>
                    <td className="py-2.5">
                      <div className="text-slate-200">{f.action}</div>
                      <span className="mt-1 inline-block rounded-full bg-slate-800 px-2 py-0.5 text-[10px] font-semibold text-amber-300 border border-amber-500/30">
                        {f.priority}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Parecer Técnico LLM */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900 p-6 shadow-xl">
        <div className="text-xs font-semibold uppercase tracking-wider text-blue-400 mb-2">
          Parecer Técnico Consolidado ({report?.model_used || 'LLM Local'})
        </div>
        {loading ? (
          <div className="py-12 text-center text-sm text-slate-400">Carregando parecer técnico...</div>
        ) : report ? (
          <div>{renderMarkdownBlocks(report.markdown_body)}</div>
        ) : (
          <div className="py-8 text-center text-sm text-slate-400">
            Nenhum relatório gerado ainda para esta inspeção.
          </div>
        )}
      </div>

      {/* Tabela de Segmentos 100 m */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-xl">
        <h3 className="mb-3 text-base font-bold text-white">
          Anexo A — Condição Determinística por Segmento (100 m)
        </h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-slate-400">
                <th className="py-2 pr-3">Segmento</th>
                <th className="py-2 pr-3">Trecho</th>
                <th className="py-2 pr-3">Ocorrências</th>
                <th className="py-2 pr-3">Índice</th>
                <th className="py-2 pr-3">Classificação</th>
                <th className="py-2">Flags Críticas</th>
              </tr>
            </thead>
            <tbody>
              {segments.map((s) => {
                const p = s.properties;
                return (
                  <tr key={p.id} className="border-b border-slate-800/60 text-slate-200">
                    <td className="py-2 pr-3 font-mono">Seg {String(p.segment_index + 1).padStart(2, '0')}</td>
                    <td className="py-2 pr-3">{p.start_m.toFixed(0)}m – {p.end_m.toFixed(0)}m</td>
                    <td className="py-2 pr-3">{p.metrics.occurrence_count || 0}</td>
                    <td className="py-2 pr-3 font-bold">{p.condition_index.toFixed(1)}</td>
                    <td className="py-2 pr-3">{p.condition_label}</td>
                    <td className="py-2 text-slate-400">{p.critical_flags.join(', ') || '—'}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Caderno Fotográfico Interativo */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-xl">
        <h3 className="mb-4 text-base font-bold text-white">
          Anexo D — Caderno Fotográfico Auditável ({occurrences.length} evidências)
        </h3>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {occurrences.map((f) => {
            const o = f.properties;
            return (
              <div
                key={o.id}
                className="overflow-hidden rounded-xl border border-slate-800 bg-slate-950 flex flex-col"
              >
                <div className="flex items-center justify-between bg-slate-900 px-3 py-2 text-xs border-b border-slate-800">
                  <span className="font-bold text-white flex items-center gap-1.5">
                    {o.occ_code} · {o.category_dnit}
                    {isUnreadableSign(o) && (
                      <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/20 px-2 py-0.5 text-[10px] font-semibold text-amber-300 border border-amber-500/40">
                        <AlertTriangle className="h-3 w-3" /> Ilegível / tipo n/d
                      </span>
                    )}
                  </span>
                  <button
                    onClick={() => onOpenOnMap({ occurrenceId: o.id })}
                    className="flex items-center gap-1 text-blue-400 hover:text-blue-300"
                  >
                    <MapPin className="h-3.5 w-3.5" /> Ir ao Mapa
                  </button>
                </div>
                <div className="grid grid-cols-2 gap-1 bg-black p-1">
                  {o.annotated_url && (
                    <img
                      src={mediaUrl(o.annotated_url)}
                      alt={o.occ_code}
                      className="h-36 w-full object-cover rounded"
                    />
                  )}
                  {o.crop_url && (
                    <img
                      src={mediaUrl(o.crop_url)}
                      alt="crop"
                      className="h-36 w-full object-cover rounded"
                    />
                  )}
                </div>
                <div className="p-3 text-xs space-y-1">
                  <div className="text-slate-400">
                    KM {((o.km_offset_m || 0) / 1000).toFixed(3)} · Dist {o.distance_m?.toFixed(1)} m · Área{' '}
                    {o.est_area_m2?.toFixed(2)} m²
                    {o.ocr_text ? ` · OCR: "${o.ocr_text}"` : ''}
                  </div>
                  <p className="text-slate-300 leading-relaxed">{o.description_pt}</p>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
