import type {
  FrameDetail,
  FrameListItem,
  InspectionSummary,
  OccurrenceFeature,
  OccurrenceItem,
  ReportDetail,
  SearchHit,
  SegmentFeature,
} from './types';

const BASE = import.meta.env.BASE_URL || '/';

function demoJsonUrl(file: string): string {
  return `${BASE}demo-data/${file}`;
}

const cache = new Map<string, Promise<unknown>>();

function loadJson<T>(file: string): Promise<T> {
  if (!cache.has(file)) {
    cache.set(
      file,
      fetch(demoJsonUrl(file)).then(async (res) => {
        if (!res.ok) {
          throw new Error(`Demo data ${res.status}: ${file}`);
        }
        return res.json();
      })
    );
  }
  return cache.get(file) as Promise<T>;
}

function normalizePt(str: string): string {
  return str
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .trim();
}

function tokenize(str: string): string[] {
  const norm = normalizePt(str);
  const raw = norm.match(/[a-z0-9]+(?:[-/,][a-z0-9]+)*/g) || [];
  const out = new Set<string>();
  for (const tok of raw) {
    if (tok.length < 2) continue;
    out.add(tok);
    for (const part of tok.split(/[-/,]/)) {
      if (part.length >= 2) out.add(part);
    }
  }
  return Array.from(out);
}

function scoreTextMatch(query: string, fields: Array<[string | null | undefined, number]>): number {
  const qNorm = normalizePt(query);
  const qTokens = tokenize(query);
  if (!qNorm) return 0;

  let score = 0;
  let maxPossible = 0;

  for (const [val, weight] of fields) {
    if (!val) continue;
    const normVal = normalizePt(val);
    if (!normVal) continue;
    maxPossible += weight;

    if (normVal.includes(qNorm)) {
      score += weight * 1.4;
    }
    if (qTokens.length > 0) {
      let matched = 0;
      for (const tok of qTokens) {
        if (normVal.includes(tok)) matched += 1;
      }
      score += weight * (matched / qTokens.length);
    }
  }

  if (score <= 0) return 0;
  const denom = Math.max(1.5, maxPossible * 0.45);
  return Math.min(0.99, Number((score / denom).toFixed(4)));
}

async function imageHistogram(src: string): Promise<number[] | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      try {
        const size = 48;
        const canvas = document.createElement('canvas');
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext('2d');
        if (!ctx) return resolve(null);
        ctx.drawImage(img, 0, 0, size, size);
        const data = ctx.getImageData(0, 0, size, size).data;
        const bins = new Array<number>(24).fill(0);
        for (let i = 0; i < data.length; i += 4) {
          bins[Math.min(7, data[i] >> 5)] += 1;
          bins[8 + Math.min(7, data[i + 1] >> 5)] += 1;
          bins[16 + Math.min(7, data[i + 2] >> 5)] += 1;
        }
        const norm = Math.sqrt(bins.reduce((s, v) => s + v * v, 0)) || 1;
        resolve(bins.map((v) => v / norm));
      } catch {
        resolve(null);
      }
    };
    img.onerror = () => resolve(null);
    img.src = src;
  });
}

function cosine(a: number[], b: number[]): number {
  let dot = 0;
  for (let i = 0; i < a.length; i++) dot += a[i] * b[i];
  return Math.max(0, Math.min(0.99, Number(dot.toFixed(4))));
}

function resolveStaticUrl(path: string | null | undefined): string {
  if (!path) return '';
  if (/^(https?:|blob:|data:)/.test(path)) return path;
  return `${BASE}${path.replace(/^\/+/, '')}`;
}

function occToSearchHit(o: OccurrenceItem, score: number): SearchHit {
  return {
    id: o.id,
    score,
    occ_code: o.occ_code,
    best_frame_id: o.best_frame_id ?? undefined,
    best_frame_filename: o.frame_filename ?? undefined,
    category_group: o.category_group,
    category_dnit: o.category_dnit,
    severity: o.severity,
    est_area_m2: o.est_area_m2,
    distance_m: o.distance_m,
    ocr_text: o.ocr_text,
    description_pt: o.description_pt,
    crop_url: o.crop_url,
    annotated_url: o.annotated_url,
    km_offset_m: o.km_offset_m,
    location:
      o.lat !== undefined && o.lon !== undefined ? { lat: o.lat, lon: o.lon } : undefined,
  };
}

function frameToSearchHit(f: FrameDetail, score: number): SearchHit {
  const frontView = f.views.find((v) => v.view_type === 'front') || f.views[0];
  return {
    id: f.id,
    score,
    filename: f.filename,
    vlm_summary_pt: f.vlm_summary_pt,
    front_url: frontView?.image_url || null,
    km_offset_m: f.km_offset_m,
    location: { lat: f.lat, lon: f.lon },
  };
}

export const staticDemoApi = {
  health: async () => ({ status: 'ok', postgis: true, qdrant: true }),

  listInspections: () => loadJson<{ items: InspectionSummary[] }>('inspections.json'),

  getMapSegments: async (inspectionId: string) => {
    const all = await loadJson<Record<string, { type: 'FeatureCollection'; features: SegmentFeature[] }>>(
      'segments_100.json'
    );
    return all[inspectionId] || { type: 'FeatureCollection' as const, features: [] };
  },

  getMapOccurrences: async (
    inspectionId: string,
    params?: { category_group?: string; severity?: string }
  ) => {
    const all = await loadJson<Record<string, { type: 'FeatureCollection'; features: OccurrenceFeature[] }>>(
      'occurrences.json'
    );
    const fc = all[inspectionId] || { type: 'FeatureCollection' as const, features: [] };
    const filtered = fc.features.filter((f) => {
      if (params?.category_group && f.properties.category_group !== params.category_group) {
        return false;
      }
      if (params?.severity && f.properties.severity !== params.severity) {
        return false;
      }
      return true;
    });
    return { type: 'FeatureCollection' as const, features: filtered };
  },

  listFrames: async (inspectionId: string) => {
    const all = await loadJson<Record<string, { items: FrameListItem[] }>>('frames.json');
    return all[inspectionId] || { items: [] };
  },

  getFrameDetail: async (frameId: string) => {
    const all = await loadJson<Record<string, FrameDetail>>('frames_detail.json');
    const item = all[frameId];
    if (!item) throw new Error('Frame não encontrado no modo demo');
    return item;
  },

  getOccurrenceDetail: async (occurrenceId: string) => {
    const all = await loadJson<Record<string, OccurrenceItem>>('occurrences_detail.json');
    const item = all[occurrenceId];
    if (!item) throw new Error('Ocorrência não encontrada no modo demo');
    return item;
  },

  searchText: async (payload: {
    query: string;
    collection: 'occurrences' | 'frames';
    limit?: number;
    inspection_id?: string;
    category_group?: string;
    severity?: string;
  }) => {
    const limit = payload.limit ?? 12;
    if (payload.collection === 'occurrences') {
      const all = await loadJson<Record<string, OccurrenceItem>>('occurrences_detail.json');
      const scored: SearchHit[] = [];
      for (const o of Object.values(all)) {
        if (payload.inspection_id && o.inspection_id !== payload.inspection_id) continue;
        if (payload.category_group && o.category_group !== payload.category_group) continue;
        if (payload.severity && o.severity !== payload.severity) continue;

        const score = scoreTextMatch(payload.query, [
          [o.ocr_text, 2.5],
          [o.category_dnit?.replace(/_/g, ' '), 2.0],
          [o.category_group?.replace(/_/g, ' '), 1.4],
          [o.subcategory_code, 2.0],
          [o.occ_code, 2.0],
          [o.description_pt, 1.8],
          [o.sign_condition, 1.2],
          [o.severity, 1.0],
        ]);
        if (score > 0) {
          scored.push(occToSearchHit(o, score));
        }
      }
      scored.sort((a, b) => b.score - a.score);
      return { collection: payload.collection, query: payload.query, items: scored.slice(0, limit) };
    }

    const allFrames = await loadJson<Record<string, FrameDetail>>('frames_detail.json');
    const scoredFrames: SearchHit[] = [];
    for (const f of Object.values(allFrames)) {
      if (payload.inspection_id && f.inspection_id !== payload.inspection_id) continue;
      const structuredStr = f.vlm_structured ? JSON.stringify(f.vlm_structured) : '';
      const score = scoreTextMatch(payload.query, [
        [f.vlm_summary_pt, 2.2],
        [f.filename, 1.5],
        [structuredStr, 1.2],
      ]);
      if (score > 0) {
        scoredFrames.push(frameToSearchHit(f, score));
      }
    }
    scoredFrames.sort((a, b) => b.score - a.score);
    return { collection: payload.collection, query: payload.query, items: scoredFrames.slice(0, limit) };
  },

  searchSimilarById: async (payload: {
    point_id: string;
    collection: 'occurrences' | 'frames';
    limit?: number;
  }) => {
    const all = await loadJson<Record<string, Record<string, SearchHit[]>>>('similar_neighbors.json');
    const hits = all[payload.collection]?.[payload.point_id] || [];
    return {
      collection: payload.collection,
      source_id: payload.point_id,
      items: hits.slice(0, payload.limit ?? 12),
    };
  },

  searchSimilarByUpload: async (
    file: File,
    collection: 'occurrences' | 'frames',
    inspectionId?: string
  ) => {
    const blobUrl = URL.createObjectURL(file);
    try {
      const qHist = await imageHistogram(blobUrl);
      if (collection === 'occurrences') {
        const all = await loadJson<Record<string, OccurrenceItem>>('occurrences_detail.json');
        const list = Object.values(all).filter((o) => !inspectionId || o.inspection_id === inspectionId);
        const hits: SearchHit[] = await Promise.all(
          list.map(async (o) => {
            const h = qHist && o.crop_url ? await imageHistogram(resolveStaticUrl(o.crop_url)) : null;
            const score = qHist && h ? cosine(qHist, h) : 0.5;
            return occToSearchHit(o, score);
          })
        );
        hits.sort((a, b) => b.score - a.score);
        return { collection, filename: file.name, items: hits.slice(0, 12) };
      }

      const allFrames = await loadJson<Record<string, FrameDetail>>('frames_detail.json');
      const list = Object.values(allFrames).filter((f) => !inspectionId || f.inspection_id === inspectionId);
      const hits: SearchHit[] = await Promise.all(
        list.map(async (f) => {
          const frontView = f.views.find((v) => v.view_type === 'front') || f.views[0];
          const h =
            qHist && frontView?.image_url
              ? await imageHistogram(resolveStaticUrl(frontView.image_url))
              : null;
          const score = qHist && h ? cosine(qHist, h) : 0.5;
          return frameToSearchHit(f, score);
        })
      );
      hits.sort((a, b) => b.score - a.score);
      return { collection, filename: file.name, items: hits.slice(0, 12) };
    } finally {
      URL.revokeObjectURL(blobUrl);
    }
  },

  getReport: async (reportId: string) => {
    const all = await loadJson<Record<string, ReportDetail>>('reports.json');
    const rep = all[reportId];
    if (!rep) throw new Error('Relatório não encontrado no modo demo');
    return rep;
  },
};
