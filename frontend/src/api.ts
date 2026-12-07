import { staticDemoApi } from './staticDemoApi';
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

export const IS_STATIC_DEMO = import.meta.env.VITE_STATIC_DEMO === 'true';

export const API_BASE =
  import.meta.env.VITE_API_BASE_URL !== undefined
    ? import.meta.env.VITE_API_BASE_URL
    : 'http://192.168.31.98:8000';

export function assetUrl(path: string | null | undefined): string {
  if (!path) return '';
  if (/^(https?:|blob:|data:)/.test(path)) return path;
  const base = import.meta.env.BASE_URL || '/';
  return `${base}${path.replace(/^\/+/, '')}`;
}

export function mediaUrl(path: string | null | undefined): string {
  if (!path) return '';
  if (/^(https?:|blob:|data:)/.test(path)) return path;
  if (IS_STATIC_DEMO) {
    return assetUrl(path);
  }
  return `${API_BASE}${path}`;
}

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, init);
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(`API ${res.status}: ${txt}`);
  }
  return res.json() as Promise<T>;
}

const liveApi = {
  health: () =>
    fetchJson<{ status: string; postgis: boolean; qdrant: boolean }>('/health'),

  listInspections: () =>
    fetchJson<{ items: InspectionSummary[] }>('/api/inspections'),

  getMapSegments: (inspectionId: string, scale = 100) =>
    fetchJson<{ type: 'FeatureCollection'; features: SegmentFeature[] }>(
      `/api/inspections/${inspectionId}/map/segments?scale=${scale}`
    ),

  getMapOccurrences: (
    inspectionId: string,
    params?: { category_group?: string; severity?: string }
  ) => {
    const q = new URLSearchParams();
    if (params?.category_group) q.set('category_group', params.category_group);
    if (params?.severity) q.set('severity', params.severity);
    const qs = q.toString() ? `?${q.toString()}` : '';
    return fetchJson<{ type: 'FeatureCollection'; features: OccurrenceFeature[] }>(
      `/api/inspections/${inspectionId}/map/occurrences${qs}`
    );
  },

  listFrames: (inspectionId: string) =>
    fetchJson<{ items: FrameListItem[] }>(
      `/api/inspections/${inspectionId}/frames`
    ),

  getFrameDetail: (frameId: string) =>
    fetchJson<FrameDetail>(`/api/frames/${frameId}`),

  getOccurrenceDetail: (occurrenceId: string) =>
    fetchJson<OccurrenceItem>(`/api/occurrences/${occurrenceId}`),

  searchText: (payload: {
    query: string;
    collection: 'occurrences' | 'frames';
    limit?: number;
    inspection_id?: string;
    category_group?: string;
    severity?: string;
  }) =>
    fetchJson<{ collection: string; query: string; items: SearchHit[] }>(
      '/api/search/text',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    ),

  searchSimilarById: (payload: {
    point_id: string;
    collection: 'occurrences' | 'frames';
    limit?: number;
    inspection_id?: string;
  }) =>
    fetchJson<{ collection: string; source_id: string; items: SearchHit[] }>(
      '/api/search/similar',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    ),

  searchSimilarByUpload: (
    file: File,
    collection: 'occurrences' | 'frames',
    inspectionId?: string
  ) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('collection', collection);
    fd.append('limit', '12');
    if (inspectionId) fd.append('inspection_id', inspectionId);
    return fetchJson<{ collection: string; filename: string; items: SearchHit[] }>(
      '/api/search/similar/upload',
      { method: 'POST', body: fd }
    );
  },

  getReport: (reportId: string) =>
    fetchJson<ReportDetail>(`/api/reports/${reportId}`),
};

export const api = IS_STATIC_DEMO ? staticDemoApi : liveApi;
