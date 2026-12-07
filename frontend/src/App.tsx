import { useEffect, useState } from 'react';
import { Camera, FileText, Map, Search, Server } from 'lucide-react';
import { API_BASE, IS_STATIC_DEMO, api, assetUrl } from './api';
import { ExplorerWorkspace } from './components/ExplorerWorkspace';
import { MapWorkspace } from './components/MapWorkspace';
import { ReportWorkspace } from './components/ReportWorkspace';
import { SearchWorkspace } from './components/SearchWorkspace';
import type {
  FrameListItem,
  InspectionSummary,
  OccurrenceFeature,
  SegmentFeature,
} from './types';

type TabKey = 'map' | 'search' | 'explorer' | 'report';

export function App() {
  const [tab, setTab] = useState<TabKey>('map');
  const [health, setHealth] = useState<{ status: string; postgis: boolean; qdrant: boolean } | null>(null);
  const [inspections, setInspections] = useState<InspectionSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string>('');

  const [segments, setSegments] = useState<SegmentFeature[]>([]);
  const [occurrences, setOccurrences] = useState<OccurrenceFeature[]>([]);
  const [frames, setFrames] = useState<FrameListItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [focusOccurrenceId, setFocusOccurrenceId] = useState<string | null>(null);
  const [focusFrameId, setFocusFrameId] = useState<string | null>(null);
  const [initialSimilar, setInitialSimilar] = useState<{
    pointId: string;
    collection: 'occurrences' | 'frames';
  } | null>(null);

  useEffect(() => {
    Promise.all([api.health(), api.listInspections()])
      .then(([h, list]) => {
        setHealth(h);
        setInspections(list.items);
        if (list.items.length > 0) {
          setSelectedId(list.items[0].id);
        }
      })
      .catch((err) => setError(`Falha ao conectar em ${API_BASE}: ${String(err)}`));
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    Promise.all([
      api.getMapSegments(selectedId, 100),
      api.getMapOccurrences(selectedId),
      api.listFrames(selectedId),
    ])
      .then(([segs, occs, frs]) => {
        setSegments(segs.features);
        setOccurrences(occs.features);
        setFrames(frs.items);
      })
      .catch((err) => setError(`Erro ao carregar dados da inspeção: ${String(err)}`));
  }, [selectedId]);

  const currentInspection = inspections.find((i) => i.id === selectedId) || null;

  const handleOpenOnMap = (target: { occurrenceId?: string; frameId?: string }) => {
    if (target.occurrenceId) setFocusOccurrenceId(target.occurrenceId);
    if (target.frameId) setFocusFrameId(target.frameId);
    setTab('map');
  };

  const handleFindSimilar = (pointId: string, collection: 'occurrences' | 'frames') => {
    setInitialSimilar({ pointId, collection });
    setTab('search');
  };

  return (
    <div className="flex h-screen w-screen flex-col overflow-hidden bg-slate-950 text-slate-100">
      {/* Top Navbar */}
      <header className="z-30 flex h-14 shrink-0 items-center justify-between border-b border-slate-800 bg-slate-900/95 px-4 backdrop-blur">
        <div className="flex items-center gap-3">
          <div className="flex h-9 shrink-0 items-center rounded-lg bg-white px-2.5 py-1 shadow-sm ring-1 ring-white/15">
            <img
              src={assetUrl('/logo-hex360.png')}
              alt="HEX360"
              className="h-6 w-auto object-contain select-none"
            />
          </div>
          <div className="hidden sm:block border-l border-slate-800 pl-3">
            <div className="text-sm font-bold leading-tight text-white">
              Road Mapping Brasil
            </div>
            <div className="text-[10px] text-slate-400">
              Inspeção Rodoviária LVC-AI · DNIT / TCU
            </div>
          </div>

          {inspections.length > 0 && (
            <select
              value={selectedId}
              onChange={(e) => setSelectedId(e.target.value)}
              className="ml-3 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200 outline-none"
            >
              {inspections.map((i) => (
                <option key={i.id} value={i.id}>
                  {i.highway_code || 'Rodovia'} · {i.name} ({(i.total_length_m / 1000).toFixed(2)} km)
                </option>
              ))}
            </select>
          )}
        </div>

        {/* Navegação principal */}
        <nav className="flex items-center gap-1 rounded-xl border border-slate-800 bg-slate-950 p-1 text-xs">
          {[
            { id: 'map', label: 'Mapa', icon: Map },
            { id: 'search', label: 'Busca IA', icon: Search },
            { id: 'explorer', label: 'Street View 360°', icon: Camera },
            { id: 'report', label: 'Relatório DNIT/TCU', icon: FileText },
          ].map((item) => {
            const Icon = item.icon;
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                onClick={() => setTab(item.id as TabKey)}
                className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition ${
                  active
                    ? 'bg-blue-600 text-white shadow'
                    : 'text-slate-400 hover:bg-slate-800 hover:text-white'
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                {item.label}
              </button>
            );
          })}
        </nav>

        {/* Status Backend GPU */}
        <div className="hidden md:flex items-center gap-2 text-[11px] text-slate-400">
          <Server className="h-3.5 w-3.5 text-slate-500" />
          <span
            className={`h-2 w-2 rounded-full ${
              health?.status === 'ok' ? 'bg-emerald-400' : 'bg-red-500'
            }`}
          />
          <span>
            {IS_STATIC_DEMO
              ? 'Demo Interativa · HEX360'
              : health?.status === 'ok'
                ? 'FastAPI · PostGIS · Qdrant OK'
                : 'Conectando ao servidor...'}
          </span>
        </div>
      </header>

      {/* Conteúdo principal */}
      <main className="relative flex-1 overflow-hidden">
        {error ? (
          <div className="m-8 rounded-2xl border border-red-500/40 bg-red-950/30 p-6 text-sm text-red-200">
            {error}
          </div>
        ) : !currentInspection ? (
          <div className="flex h-full items-center justify-center text-sm text-slate-400">
            Carregando inspeção do servidor GPU ({API_BASE})...
          </div>
        ) : tab === 'map' ? (
          <MapWorkspace
            inspection={currentInspection}
            segments={segments}
            occurrences={occurrences}
            frames={frames}
            focusOccurrenceId={focusOccurrenceId}
            focusFrameId={focusFrameId}
            onClearFocus={() => {
              setFocusOccurrenceId(null);
              setFocusFrameId(null);
            }}
            onFindSimilar={handleFindSimilar}
          />
        ) : tab === 'search' ? (
          <SearchWorkspace
            inspection={currentInspection}
            initialSimilar={initialSimilar}
            onConsumeInitialSimilar={() => setInitialSimilar(null)}
            onOpenOnMap={handleOpenOnMap}
          />
        ) : tab === 'explorer' ? (
          <ExplorerWorkspace frames={frames} onOpenOnMap={handleOpenOnMap} />
        ) : (
          <ReportWorkspace
            inspection={currentInspection}
            segments={segments}
            occurrences={occurrences}
            onOpenOnMap={handleOpenOnMap}
          />
        )}
      </main>
    </div>
  );
}

export default App;
