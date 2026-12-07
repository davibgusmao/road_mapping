import { useEffect, useRef, useState } from 'react';
import maplibregl from 'maplibre-gl';
import {
  AlertTriangle,
  Camera,
  Eye,
  Layers,
  MapPin,
  Search,
  ShieldAlert,
  Signpost,
  X,
} from 'lucide-react';
import { api, mediaUrl } from '../api';
import type {
  FrameDetail,
  FrameListItem,
  InspectionSummary,
  OccurrenceFeature,
  OccurrenceItem,
  SegmentFeature,
} from '../types';
import { Panorama360 } from './Panorama360';

interface MapWorkspaceProps {
  inspection: InspectionSummary;
  segments: SegmentFeature[];
  occurrences: OccurrenceFeature[];
  frames: FrameListItem[];
  focusOccurrenceId: string | null;
  focusFrameId: string | null;
  onClearFocus: () => void;
  onFindSimilar: (pointId: string, collection: 'occurrences' | 'frames') => void;
}

const SEV_LABELS: Record<string, string> = {
  low: 'Baixa',
  medium: 'Média',
  high: 'Alta',
  critical: 'Crítica',
};

const SEV_BADGE: Record<string, string> = {
  low: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40',
  medium: 'bg-amber-500/20 text-amber-300 border-amber-500/40',
  high: 'bg-orange-500/20 text-orange-300 border-orange-500/40',
  critical: 'bg-red-500/20 text-red-300 border-red-500/40',
};

const GROUP_LABELS: Record<string, string> = {
  pavimento: 'Pavimento',
  sinalizacao_vertical: 'Sinalização Vertical',
  seguranca_imediata: 'Segurança Imediata',
  drenagem: 'Drenagem / Defensas',
  acostamento: 'Acostamento',
};

export function isUnreadableSign(occ: OccurrenceItem): boolean {
  if (occ.category_group !== 'sinalizacao_vertical') return false;
  const cond = (occ.sign_condition || '').toLowerCase();
  const noOcr = !occ.ocr_text || occ.ocr_text.trim() === '' || occ.ocr_text.trim().toLowerCase() === 'null';
  if (!noOcr) return false;
  return (
    occ.category_dnit === 'placa_ilegivel' ||
    cond === 'ilegivel' ||
    cond === 'obstruida_vegetacao' ||
    !occ.subcategory_code
  );
}

export function MapWorkspace({
  inspection,
  segments,
  occurrences,
  frames,
  focusOccurrenceId,
  focusFrameId,
  onClearFocus,
  onFindSimilar,
}: MapWorkspaceProps) {
  const mapContainerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const [mapReady, setMapReady] = useState(false);

  const [basemap, setBasemap] = useState<'satellite' | 'esri' | 'streets'>('satellite');
  const [filterGroup, setFilterGroup] = useState<string>('all');
  const [filterSeverity, setFilterSeverity] = useState<string>('all');
  const [showFrames, setShowFrames] = useState(true);
  const [showSegments, setShowSegments] = useState(true);

  const [selectedOcc, setSelectedOcc] = useState<OccurrenceItem | null>(null);
  const [selectedFrame, setSelectedFrame] = useState<FrameDetail | null>(null);
  const [activeViewTab, setActiveViewTab] = useState<'360' | 'front' | 'right' | 'side_right' | 'rear' | 'side_left' | 'left'>('360');
  const [loadingDrawer, setLoadingDrawer] = useState(false);

  const filteredOccurrences = occurrences.filter((f) => {
    if (filterGroup === 'placa_ilegivel') {
      if (!isUnreadableSign(f.properties)) return false;
    } else if (filterGroup !== 'all' && f.properties.category_group !== filterGroup) {
      return false;
    }
    if (filterSeverity !== 'all' && f.properties.severity !== filterSeverity) return false;
    return true;
  });

  const openOccurrence = async (occId: string) => {
    setLoadingDrawer(true);
    setSelectedFrame(null);
    try {
      const detail = await api.getOccurrenceDetail(occId);
      setSelectedOcc(detail);
      if (detail.lon && detail.lat && mapRef.current) {
        mapRef.current.flyTo({ center: [detail.lon, detail.lat], zoom: 17.5, duration: 700 });
      }
    } finally {
      setLoadingDrawer(false);
    }
  };

  const openFrame = async (frameId: string) => {
    setLoadingDrawer(true);
    setSelectedOcc(null);
    try {
      const detail = await api.getFrameDetail(frameId);
      setSelectedFrame(detail);
      setActiveViewTab('360');
      if (mapRef.current) {
        mapRef.current.flyTo({ center: [detail.lon, detail.lat], zoom: 17.2, duration: 700 });
      }
    } finally {
      setLoadingDrawer(false);
    }
  };

  // Inicializa MapLibre GL com Satélite Esri + OSM
  useEffect(() => {
    if (!mapContainerRef.current) return;

    const map = new maplibregl.Map({
      container: mapContainerRef.current,
      style: {
        version: 8,
        sources: {
          satellite: {
            type: 'raster',
            tiles: [
              'https://mt0.google.com/vt/lyrs=y&x={x}&y={y}&z={z}',
              'https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}',
              'https://mt2.google.com/vt/lyrs=y&x={x}&y={y}&z={z}',
              'https://mt3.google.com/vt/lyrs=y&x={x}&y={y}&z={z}',
            ],
            tileSize: 256,
            maxzoom: 19,
            attribution: 'Google Satellite Hybrid',
          },
          esri: {
            type: 'raster',
            tiles: [
              'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
            ],
            tileSize: 256,
            maxzoom: 17,
            attribution: 'Esri World Imagery',
          },
          streets: {
            type: 'raster',
            tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
            tileSize: 256,
            maxzoom: 18,
            attribution: '© OpenStreetMap',
          },
        },
        layers: [
          { id: 'basemap-satellite', type: 'raster', source: 'satellite', layout: { visibility: 'visible' } },
          { id: 'basemap-esri', type: 'raster', source: 'esri', layout: { visibility: 'none' } },
          { id: 'basemap-streets', type: 'raster', source: 'streets', layout: { visibility: 'none' } },
        ],
      },
      center: [-47.5245, -15.5818],
      zoom: 15,
    });

    map.addControl(new maplibregl.NavigationControl(), 'bottom-left');

    map.on('load', () => {
      // Ícone customizado Retina (Canvas 2D) para placa detectada mas ilegível / tipo não identificado
      const iconSize = 48;
      const c = document.createElement('canvas');
      c.width = iconSize;
      c.height = iconSize;
      const ctx = c.getContext('2d');
      if (ctx) {
        // Triângulo de alerta âmbar com borda escura + ponto de interrogação/alerta
        ctx.beginPath();
        ctx.moveTo(iconSize / 2, 4);
        ctx.lineTo(iconSize - 4, iconSize - 6);
        ctx.lineTo(4, iconSize - 6);
        ctx.closePath();
        ctx.fillStyle = '#f59e0b';
        ctx.fill();
        ctx.lineWidth = 4;
        ctx.strokeStyle = '#0f172a';
        ctx.lineJoin = 'round';
        ctx.stroke();

        ctx.fillStyle = '#0f172a';
        ctx.font = '900 22px system-ui, -apple-system, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText('?', iconSize / 2, iconSize * 0.62);

        map.addImage('sign-unreadable-icon', ctx.getImageData(0, 0, iconSize, iconSize), {
          pixelRatio: 2,
        });
      }

      // 1. Segmentos 100m coloridos por condição LVC-AI
      map.addSource('segments', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: 'segments-line-casing',
        type: 'line',
        source: 'segments',
        paint: {
          'line-color': '#020617',
          'line-width': 10,
          'line-opacity': 0.75,
        },
        layout: { 'line-cap': 'round', 'line-join': 'round' },
      });
      map.addLayer({
        id: 'segments-line',
        type: 'line',
        source: 'segments',
        paint: {
          'line-width': 6,
          'line-color': [
            'step',
            ['get', 'condition_index'],
            '#ef4444', // <40 Péssimo
            40,
            '#f97316', // 40-59 Ruim
            60,
            '#eab308', // 60-79 Regular
            80,
            '#22c55e', // >=80 Bom
          ],
        },
        layout: { 'line-cap': 'round', 'line-join': 'round' },
      });

      // 2. Pontos de captura 360°
      map.addSource('frames', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: 'frames-circle',
        type: 'circle',
        source: 'frames',
        paint: {
          'circle-radius': 6,
          'circle-color': '#38bdf8',
          'circle-stroke-width': 1.8,
          'circle-stroke-color': '#0f172a',
          'circle-opacity': 0.9,
        },
      });

      // 3. Ocorrências auditadas
      map.addSource('occurrences', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      // Círculo normal para ocorrências identificadas (esconde onde há placa ilegível para mostrar o triângulo de alerta)
      map.addLayer({
        id: 'occurrences-circle',
        type: 'circle',
        source: 'occurrences',
        filter: ['!=', ['get', 'unreadable_sign'], true],
        paint: {
          'circle-radius': [
            'match',
            ['get', 'severity'],
            'critical', 11,
            'high', 10,
            'medium', 8.5,
            7.5,
          ],
          'circle-color': [
            'match',
            ['get', 'category_group'],
            'sinalizacao_vertical', '#3b82f6',
            'seguranca_imediata', '#ef4444',
            'pavimento', '#f97316',
            '#a855f7',
          ],
          'circle-stroke-width': 2.5,
          'circle-stroke-color': '#ffffff',
        },
      });

      // Triângulo de alerta âmbar "?" para placas detectadas mas ilegíveis / tipo não identificado
      map.addLayer({
        id: 'occurrences-unreadable-icon',
        type: 'symbol',
        source: 'occurrences',
        filter: ['==', ['get', 'unreadable_sign'], true],
        layout: {
          'icon-image': 'sign-unreadable-icon',
          'icon-size': 1.15,
          'icon-allow-overlap': true,
          'icon-ignore-placement': true,
        },
      });

      // 4. Destaque visual do ponto selecionado (halo + núcleo amarelo vibrante no topo)
      map.addSource('selected-point', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: 'selected-point-halo',
        type: 'circle',
        source: 'selected-point',
        paint: {
          'circle-radius': 20,
          'circle-color': '#facc15',
          'circle-opacity': 0.30,
          'circle-stroke-width': 2,
          'circle-stroke-color': '#fde047',
          'circle-stroke-opacity': 0.85,
        },
      });
      map.addLayer({
        id: 'selected-point-core',
        type: 'circle',
        source: 'selected-point',
        paint: {
          'circle-radius': 10,
          'circle-color': '#facc15',
          'circle-stroke-width': 3,
          'circle-stroke-color': '#0f172a',
        },
      });

      map.on('click', (e) => {
        const occHits = map.queryRenderedFeatures(e.point, {
          layers: ['occurrences-unreadable-icon', 'occurrences-circle'],
        });
        if (occHits.length > 0) {
          const id = occHits[0].properties?.id;
          if (id) void openOccurrence(String(id));
          return;
        }
        const frameHits = map.queryRenderedFeatures(e.point, { layers: ['frames-circle'] });
        if (frameHits.length > 0) {
          const id = frameHits[0].properties?.id;
          if (id) void openFrame(String(id));
        }
      });

      for (const layerId of ['occurrences-unreadable-icon', 'occurrences-circle', 'frames-circle']) {
        map.on('mouseenter', layerId, () => {
          map.getCanvas().style.cursor = 'pointer';
        });
        map.on('mouseleave', layerId, () => {
          map.getCanvas().style.cursor = '';
        });
      }

      setMapReady(true);
    });

    mapRef.current = map;
    return () => {
      map.remove();
      mapRef.current = null;
      setMapReady(false);
    };
  }, []);

  // Atualiza basemap e visibilidade das camadas
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    map.setLayoutProperty('basemap-satellite', 'visibility', basemap === 'satellite' ? 'visible' : 'none');
    map.setLayoutProperty('basemap-esri', 'visibility', basemap === 'esri' ? 'visible' : 'none');
    map.setLayoutProperty('basemap-streets', 'visibility', basemap === 'streets' ? 'visible' : 'none');
    map.setLayoutProperty('frames-circle', 'visibility', showFrames ? 'visible' : 'none');
    map.setLayoutProperty('segments-line', 'visibility', showSegments ? 'visible' : 'none');
    map.setLayoutProperty('segments-line-casing', 'visibility', showSegments ? 'visible' : 'none');
  }, [basemap, showFrames, showSegments, mapReady]);

  // Atualiza fontes GeoJSON no mapa
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;

    (map.getSource('segments') as maplibregl.GeoJSONSource | undefined)?.setData({
      type: 'FeatureCollection',
      features: segments,
    });

    (map.getSource('frames') as maplibregl.GeoJSONSource | undefined)?.setData({
      type: 'FeatureCollection',
      features: frames.map((f) => ({
        type: 'Feature',
        id: f.id,
        geometry: { type: 'Point', coordinates: [f.lon, f.lat] },
        properties: { id: f.id, filename: f.filename, km_offset_m: f.km_offset_m },
      })),
    });

    (map.getSource('occurrences') as maplibregl.GeoJSONSource | undefined)?.setData({
      type: 'FeatureCollection',
      features: filteredOccurrences.map((f) => ({
        ...f,
        properties: {
          ...f.properties,
          unreadable_sign: isUnreadableSign(f.properties),
        },
      })),
    });

    // Ajusta zoom inicial na extensão da rodovia
    if (frames.length >= 2) {
      const bounds = new maplibregl.LngLatBounds();
      for (const f of frames) bounds.extend([f.lon, f.lat]);
      map.fitBounds(bounds, { padding: 70, maxZoom: 16.5, duration: 500 });
    }
  }, [segments, frames, filteredOccurrences, mapReady]);

  // Destaca no mapa o ponto (ocorrência ou captura 360°) atualmente selecionado
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const src = map.getSource('selected-point') as maplibregl.GeoJSONSource | undefined;
    if (!src) return;

    const coords: [number, number] | null =
      selectedOcc?.lon != null && selectedOcc?.lat != null
        ? [selectedOcc.lon, selectedOcc.lat]
        : selectedFrame
        ? [selectedFrame.lon, selectedFrame.lat]
        : null;

    src.setData({
      type: 'FeatureCollection',
      features: coords
        ? [
            {
              type: 'Feature',
              geometry: { type: 'Point', coordinates: coords },
              properties: {},
            },
          ]
        : [],
    });
  }, [selectedOcc, selectedFrame, mapReady]);

  // Foco externo vindo da Busca ou do Relatório
  useEffect(() => {
    if (focusOccurrenceId && mapReady) {
      void openOccurrence(focusOccurrenceId);
      onClearFocus();
    } else if (focusFrameId && mapReady) {
      void openFrame(focusFrameId);
      onClearFocus();
    }
  }, [focusOccurrenceId, focusFrameId, mapReady]);

  const signCount = occurrences.filter((o) => o.properties.category_group === 'sinalizacao_vertical').length;
  const unreadableSignCount = occurrences.filter((o) => isUnreadableSign(o.properties)).length;
  const alertCount = occurrences.filter((o) => o.properties.category_group === 'seguranca_imediata').length;

  return (
    <div className="relative flex h-full w-full overflow-hidden">
      {/* Mapa principal */}
      <div className="relative flex-1 h-full">
        <div ref={mapContainerRef} className="h-full w-full" />

        {/* Barra superior flutuante: KPIs + Filtros */}
        <div className="pointer-events-none absolute top-4 left-4 right-4 z-10 flex flex-wrap items-start justify-between gap-3">
          {/* KPIs do trecho */}
          <div className="pointer-events-auto flex flex-wrap items-center gap-2 rounded-xl border border-slate-700/80 bg-slate-900/90 px-3.5 py-2 backdrop-blur-md shadow-xl">
            <div className="pr-3 border-r border-slate-700">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">Rodovia</div>
              <div className="text-sm font-bold text-white">
                {inspection.highway_code || 'BR'} · {(inspection.total_length_m / 1000).toFixed(2)} km
              </div>
            </div>
            <div className="px-2">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">Índice LVC-AI</div>
              <div className="text-sm font-bold text-emerald-400">
                {inspection.avg_condition_index ?? '—'}/100
              </div>
            </div>
            <div className="px-2">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">Ocorrências</div>
              <div className="text-sm font-bold text-white">{filteredOccurrences.length}</div>
            </div>
            <div className="px-2 flex items-center gap-1.5 text-xs text-blue-300">
              <Signpost className="h-3.5 w-3.5" /> {signCount} placas
            </div>
            {unreadableSignCount > 0 && (
              <div className="px-2 flex items-center gap-1.5 text-xs text-amber-300">
                <AlertTriangle className="h-3.5 w-3.5" /> {unreadableSignCount} ilegível
              </div>
            )}
            <div className="px-2 flex items-center gap-1.5 text-xs text-red-300">
              <ShieldAlert className="h-3.5 w-3.5" /> {alertCount} alertas
            </div>
          </div>

          {/* Controles de camada e filtro */}
          <div className="pointer-events-auto flex flex-wrap items-center gap-2 rounded-xl border border-slate-700/80 bg-slate-900/90 p-2 backdrop-blur-md shadow-xl text-xs">
            <select
              value={filterGroup}
              onChange={(e) => setFilterGroup(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-slate-200 outline-none"
            >
              <option value="all">Todas categorias</option>
              <option value="sinalizacao_vertical">Sinalização Vertical</option>
              <option value="placa_ilegivel">⚠ Placas Ilegíveis / Tipo n/d</option>
              <option value="seguranca_imediata">Segurança Imediata</option>
              <option value="pavimento">Pavimento</option>
              <option value="drenagem">Drenagem / Defensas</option>
            </select>

            <select
              value={filterSeverity}
              onChange={(e) => setFilterSeverity(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-slate-200 outline-none"
            >
              <option value="all">Todas severidades</option>
              <option value="critical">Crítica</option>
              <option value="high">Alta</option>
              <option value="medium">Média</option>
              <option value="low">Baixa</option>
            </select>

            <button
              onClick={() => setShowSegments((v) => !v)}
              className={`rounded-lg border px-2.5 py-1.5 transition ${
                showSegments
                  ? 'border-emerald-500/60 bg-emerald-500/20 text-emerald-300'
                  : 'border-slate-700 bg-slate-800 text-slate-400'
              }`}
            >
              Segmentos 100m
            </button>

            <button
              onClick={() => setShowFrames((v) => !v)}
              className={`rounded-lg border px-2.5 py-1.5 transition ${
                showFrames
                  ? 'border-sky-500/60 bg-sky-500/20 text-sky-300'
                  : 'border-slate-700 bg-slate-800 text-slate-400'
              }`}
            >
              Pontos 360°
            </button>

            <button
              onClick={() =>
                setBasemap((b) => (b === 'satellite' ? 'esri' : b === 'esri' ? 'streets' : 'satellite'))
              }
              className="flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-slate-200 hover:bg-slate-700"
            >
              <Layers className="h-3.5 w-3.5" />
              {basemap === 'satellite' ? 'Satélite' : basemap === 'esri' ? 'Esri' : 'Mapa'}
            </button>
          </div>
        </div>

        {/* Legenda inferior direita */}
        <div className="pointer-events-auto absolute bottom-5 right-4 z-10 rounded-xl border border-slate-700/80 bg-slate-900/90 px-3 py-2 text-[11px] backdrop-blur-md">
          <div className="flex flex-wrap items-center gap-3 text-slate-300">
            <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-blue-500 ring-1 ring-white" /> Placa</span>
            <span className="flex items-center gap-1.5">
              <AlertTriangle className="h-3.5 w-3.5 text-amber-400" />
              Placa ilegível (?)
            </span>
            <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-red-500 ring-1 ring-white" /> Objeto / Alerta</span>
            <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-orange-500 ring-1 ring-white" /> Pavimento</span>
            <span className="flex items-center gap-1.5"><span className="h-2 w-2 rounded-full bg-sky-400" /> Captura 360°</span>
          </div>
        </div>
      </div>

      {/* Drawer lateral direito: Detalhe de Ocorrência ou Ponto 360° */}
      {(selectedOcc || selectedFrame || loadingDrawer) && (
        <aside className="z-20 flex h-full w-[440px] max-w-[92vw] flex-col border-l border-slate-800 bg-slate-900/98 shadow-2xl">
          <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
            <div className="flex items-center gap-2">
              {selectedOcc ? (
                <>
                  <MapPin className="h-4 w-4 text-blue-400" />
                  <span className="font-semibold text-white">{selectedOcc.occ_code}</span>
                  <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${SEV_BADGE[selectedOcc.severity] || ''}`}>
                    {SEV_LABELS[selectedOcc.severity] || selectedOcc.severity}
                  </span>
                </>
              ) : selectedFrame ? (
                <>
                  <Camera className="h-4 w-4 text-sky-400" />
                  <span className="font-semibold text-white">{selectedFrame.filename}</span>
                  <span className="text-xs text-slate-400">
                    KM {(selectedFrame.km_offset_m / 1000).toFixed(3)}
                  </span>
                </>
              ) : (
                <span className="text-sm text-slate-400">Carregando...</span>
              )}
            </div>
            <button
              onClick={() => {
                setSelectedOcc(null);
                setSelectedFrame(null);
              }}
              className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="flex-1 overflow-y-auto p-4 space-y-4">
            {loadingDrawer && (
              <div className="py-12 text-center text-sm text-slate-400">
                Carregando evidências do servidor...
              </div>
            )}

            {/* DETALHE DA OCORRÊNCIA */}
            {!loadingDrawer && selectedOcc && (
              <>
                {isUnreadableSign(selectedOcc) && (
                  <div className="flex items-start gap-2.5 rounded-xl border border-amber-500/50 bg-amber-500/15 p-3 text-xs text-amber-200">
                    <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400 mt-0.5" />
                    <div>
                      <div className="font-bold text-amber-300">
                        Placa detectada — ilegível ou tipo não identificado
                      </div>
                      <div className="mt-0.5 text-[11px] text-amber-100/90">
                        O sistema confirmou uma placa de sinalização vertical neste ponto, mas não foi possível ler o texto ou identificar o código CONTRAN (distância, desgaste, chuva ou ângulo). Recomenda-se verificação visual/campo.
                      </div>
                    </div>
                  </div>
                )}

                <div className="space-y-2">
                  {selectedOcc.annotated_url && (
                    <div className="overflow-hidden rounded-xl border border-slate-700 bg-black">
                      <img
                        src={mediaUrl(selectedOcc.annotated_url)}
                        alt={selectedOcc.occ_code}
                        className="w-full object-contain max-h-56"
                      />
                    </div>
                  )}
                  {selectedOcc.crop_url && (
                    <div className="flex items-center gap-3 rounded-xl border border-slate-800 bg-slate-950/80 p-2.5">
                      <img
                        src={mediaUrl(selectedOcc.crop_url)}
                        alt="Recorte"
                        className="h-24 w-28 rounded-lg object-cover border border-slate-700 bg-black"
                      />
                      <div className="min-w-0 flex-1 space-y-1 text-xs">
                        <div className="font-semibold text-slate-200">
                          {GROUP_LABELS[selectedOcc.category_group] || selectedOcc.category_group}
                        </div>
                        <div className="text-slate-400">
                          Classe DNIT: <span className="text-slate-200">{selectedOcc.category_dnit}</span>
                        </div>
                        {selectedOcc.ocr_text && (
                          <div className="rounded bg-blue-500/15 px-2 py-1 font-mono text-[11px] text-blue-200 border border-blue-500/30">
                            OCR: {selectedOcc.ocr_text}
                          </div>
                        )}
                      </div>
                    </div>
                  )}
                </div>

                {/* Métricas 3D & GPS */}
                <div className="grid grid-cols-3 gap-2 text-center">
                  <div className="rounded-lg border border-slate-800 bg-slate-950 p-2">
                    <div className="text-[10px] uppercase text-slate-400">Distância</div>
                    <div className="text-sm font-bold text-white">{selectedOcc.distance_m?.toFixed(1) ?? '—'} m</div>
                  </div>
                  <div className="rounded-lg border border-slate-800 bg-slate-950 p-2">
                    <div className="text-[10px] uppercase text-slate-400">Área Est.</div>
                    <div className="text-sm font-bold text-white">{selectedOcc.est_area_m2?.toFixed(2) ?? '—'} m²</div>
                  </div>
                  <div className="rounded-lg border border-slate-800 bg-slate-950 p-2">
                    <div className="text-[10px] uppercase text-slate-400">KM Rel.</div>
                    <div className="text-sm font-bold text-white">
                      {((selectedOcc.km_offset_m || 0) / 1000).toFixed(3)}
                    </div>
                  </div>
                </div>

                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3 space-y-1.5 text-xs">
                  <div className="font-semibold text-slate-300">Parecer Auditado (VLM)</div>
                  <p className="text-slate-200 leading-relaxed">{selectedOcc.description_pt}</p>
                  <div className="pt-2 border-t border-slate-800 text-[11px] text-slate-400 flex justify-between">
                    <span>GPS: {selectedOcc.lat?.toFixed(6)}, {selectedOcc.lon?.toFixed(6)}</span>
                    <span>Frame: {selectedOcc.frame_filename}</span>
                  </div>
                </div>

                <div className="flex gap-2">
                  <button
                    onClick={() => onFindSimilar(selectedOcc.id, 'occurrences')}
                    className="flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-blue-600 px-3 py-2 text-xs font-semibold text-white hover:bg-blue-500 transition"
                  >
                    <Search className="h-3.5 w-3.5" /> Buscar parecidos (SigLIP 2)
                  </button>
                  {selectedOcc.best_frame_id && (
                    <button
                      onClick={() => void openFrame(selectedOcc.best_frame_id!)}
                      className="flex items-center justify-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-semibold text-slate-200 hover:bg-slate-700 transition"
                    >
                      <Eye className="h-3.5 w-3.5" /> Abrir 360°
                    </button>
                  )}
                </div>
              </>
            )}

            {/* DETALHE DO FRAME 360° */}
            {!loadingDrawer && selectedFrame && (
              <>
                <div className="flex flex-wrap gap-1.5">
                  {(['360', 'front', 'right', 'side_right', 'rear', 'side_left', 'left'] as const).map((tab) => (
                    <button
                      key={tab}
                      onClick={() => setActiveViewTab(tab)}
                      className={`rounded-lg px-2 py-1 text-[11px] font-medium transition ${
                        activeViewTab === tab
                          ? 'bg-sky-600 text-white'
                          : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                      }`}
                    >
                      {tab === '360'
                        ? '360°'
                        : tab === 'front'
                        ? 'Frontal'
                        : tab === 'right'
                        ? 'Dir +40°'
                        : tab === 'side_right'
                        ? 'Lat Dir +105°'
                        : tab === 'rear'
                        ? 'Traseira'
                        : tab === 'side_left'
                        ? 'Lat Esq -105°'
                        : 'Esq -40°'}
                    </button>
                  ))}
                </div>

                {activeViewTab === '360' && selectedFrame.raw_360_url ? (
                  <Panorama360
                    src={mediaUrl(selectedFrame.raw_360_url)}
                    caption={`${selectedFrame.filename} · KM ${(selectedFrame.km_offset_m / 1000).toFixed(3)}`}
                    heightClass="h-64"
                  />
                ) : (
                  <div className="overflow-hidden rounded-xl border border-slate-700 bg-black">
                    <img
                      src={mediaUrl(
                        selectedFrame.views.find((v) => v.view_type === activeViewTab)?.image_url
                      )}
                      alt={activeViewTab}
                      className="w-full object-contain max-h-64"
                    />
                  </div>
                )}

                <div className="grid grid-cols-3 gap-2 text-center">
                  <div className="rounded-lg border border-slate-800 bg-slate-950 p-2">
                    <div className="text-[10px] uppercase text-slate-400">Velocidade</div>
                    <div className="text-sm font-bold text-white">{selectedFrame.speed_kmh} km/h</div>
                  </div>
                  <div className="rounded-lg border border-slate-800 bg-slate-950 p-2">
                    <div className="text-[10px] uppercase text-slate-400">Azimute</div>
                    <div className="text-sm font-bold text-white">{selectedFrame.heading_deg}°</div>
                  </div>
                  <div className="rounded-lg border border-slate-800 bg-slate-950 p-2">
                    <div className="text-[10px] uppercase text-slate-400">Clima</div>
                    <div className="text-xs font-bold text-sky-300 capitalize">
                      {String(selectedFrame.weather_flags?.tempo || 'n/d')}
                    </div>
                  </div>
                </div>

                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3 space-y-1.5 text-xs">
                  <div className="font-semibold text-slate-300">Análise Textual da Cena (Qwen3-VL-8B)</div>
                  <p className="text-slate-200 leading-relaxed">
                    {selectedFrame.vlm_summary_pt || 'Sem análise textual registrada.'}
                  </p>
                </div>

                {selectedFrame.occurrences.length > 0 && (
                  <div className="space-y-2">
                    <div className="text-xs font-semibold text-slate-300">
                      Ocorrências neste ponto ({selectedFrame.occurrences.length})
                    </div>
                    {selectedFrame.occurrences.map((o) => (
                      <button
                        key={o.id}
                        onClick={() => void openOccurrence(o.id)}
                        className="flex w-full items-center gap-3 rounded-xl border border-slate-800 bg-slate-950 p-2 text-left hover:border-blue-500/60 transition"
                      >
                        {o.crop_url && (
                          <img
                            src={mediaUrl(o.crop_url)}
                            alt={o.occ_code}
                            className="h-12 w-14 rounded object-cover"
                          />
                        )}
                        <div className="min-w-0 flex-1 text-xs">
                          <div className="font-semibold text-white">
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

                <button
                  onClick={() => onFindSimilar(selectedFrame.id, 'frames')}
                  className="flex w-full items-center justify-center gap-1.5 rounded-xl bg-sky-600 px-3 py-2 text-xs font-semibold text-white hover:bg-sky-500 transition"
                >
                  <Search className="h-3.5 w-3.5" /> Buscar trechos visualmente parecidos
                </button>
              </>
            )}
          </div>
        </aside>
      )}
    </div>
  );
}
