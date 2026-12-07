export interface InspectionSummary {
  id: string;
  name: string;
  highway_code: string | null;
  captured_at: string | null;
  camera_model: string;
  camera_height_m: number;
  total_length_m: number;
  frame_count: number;
  weather_summary: {
    dominant_weather?: string;
    wet_road_frames?: number;
    total_frames?: number;
    wet_road_pct?: number;
  };
  status: string;
  occurrence_count: number;
  avg_condition_index: number | null;
  latest_report_id: string | null;
}

export interface FrameListItem {
  id: string;
  seq_index: number;
  filename: string;
  captured_at: string | null;
  lat: number;
  lon: number;
  heading_deg: number;
  speed_kmh: number;
  km_offset_m: number;
  weather_flags: Record<string, unknown>;
  lens_quality_score: number | null;
  vlm_summary_pt: string | null;
  front_url: string | null;
  occurrence_count: number;
}

export interface FrameViewItem {
  id: string;
  view_type: 'front' | 'right' | 'side_right' | 'rear' | 'side_left' | 'left';
  yaw_deg: number;
  pitch_deg: number;
  fov_deg: number;
  width_px: number;
  height_px: number;
  lens_blur_score: number | null;
  image_url: string | null;
}

export interface OccurrenceItem {
  id: string;
  occ_code: string;
  inspection_id?: string;
  best_frame_id?: string | null;
  frame_filename?: string | null;
  view_type?: string | null;
  category_group: string;
  category_dnit: string;
  subcategory_code?: string | null;
  severity: 'low' | 'medium' | 'high' | 'critical';
  confidence?: number;
  lat?: number;
  lon?: number;
  km_offset_m?: number;
  distance_m?: number | null;
  est_width_m?: number | null;
  est_length_m?: number | null;
  est_area_m2?: number | null;
  ocr_text?: string | null;
  sign_condition?: string | null;
  description_pt?: string | null;
  crop_url?: string | null;
  annotated_url?: string | null;
  raw_360_url?: string | null;
  evidence_frame_ids?: Array<{
    det_id: string;
    frame_filename: string;
    view_type: string;
    distance_m: number;
    score: number;
  }>;
}

export interface FrameDetail extends FrameListItem {
  inspection_id: string;
  altitude_m: number | null;
  raw_360_url: string | null;
  vlm_structured: Record<string, unknown>;
  views: FrameViewItem[];
  occurrences: OccurrenceItem[];
}

export interface SegmentFeature {
  type: 'Feature';
  id: string;
  geometry: { type: 'LineString'; coordinates: [number, number][] };
  properties: {
    id: string;
    scale_m: number;
    segment_index: number;
    start_m: number;
    end_m: number;
    metrics: {
      occurrence_count?: number;
      by_category?: Record<string, number>;
      by_severity?: Record<string, number>;
      pavement_damaged_area_m2?: number;
    };
    condition_index: number;
    condition_label: string;
    critical_flags: string[];
  };
}

export interface OccurrenceFeature {
  type: 'Feature';
  id: string;
  geometry: { type: 'Point'; coordinates: [number, number] };
  properties: OccurrenceItem;
}

export interface SearchHit {
  id: string;
  score: number;
  occ_code?: string;
  filename?: string;
  best_frame_id?: string;
  best_frame_filename?: string;
  category_group?: string;
  category_dnit?: string;
  severity?: 'low' | 'medium' | 'high' | 'critical';
  est_area_m2?: number | null;
  distance_m?: number | null;
  ocr_text?: string | null;
  description_pt?: string | null;
  vlm_summary_pt?: string | null;
  km_offset_m?: number;
  location?: { lat: number; lon: number };
  crop_url?: string | null;
  annotated_url?: string | null;
  front_url?: string | null;
}

export interface AuditFinding {
  id: string;
  title: string;
  criteria: string;
  evidence: string;
  risk: string;
  action: string;
  priority: string;
}

export interface ReportDetail {
  id: string;
  inspection_id: string;
  generated_at: string;
  model_used: string;
  summary_json: {
    inspection: Record<string, unknown>;
    km_ref_label?: string;
    evidence_hash?: string;
    kpis: Record<string, unknown>;
    audit_findings?: AuditFinding[];
    worst_segments_100m: Array<Record<string, unknown>>;
    charts?: {
      longitudinal?: string;
      map?: string;
      distribution?: string;
      pathology?: string;
    };
  };
  markdown_body: string;
  downloads: Record<string, string>;
}
