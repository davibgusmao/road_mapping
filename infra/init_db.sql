CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- 1. Inspeções (cada levantamento/trecho processado)
CREATE TABLE IF NOT EXISTS inspections (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name TEXT NOT NULL,
    highway_code TEXT,
    captured_at TIMESTAMPTZ,
    camera_model TEXT DEFAULT 'GoPro Max',
    camera_height_m DOUBLE PRECISION DEFAULT 1.7,
    total_length_m DOUBLE PRECISION DEFAULT 0.0,
    frame_count INTEGER DEFAULT 0,
    weather_summary JSONB DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'pending',
    source_path TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Frames 360° originais georreferenciados
CREATE TABLE IF NOT EXISTS frames (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    inspection_id UUID NOT NULL REFERENCES inspections(id) ON DELETE CASCADE,
    seq_index INTEGER NOT NULL,
    filename TEXT NOT NULL,
    captured_at TIMESTAMPTZ,
    geom GEOMETRY(Point, 4326) NOT NULL,
    altitude_m DOUBLE PRECISION,
    heading_deg DOUBLE PRECISION,
    speed_kmh DOUBLE PRECISION,
    km_offset_m DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    raw_360_path TEXT NOT NULL,
    weather_flags JSONB DEFAULT '{}'::jsonb,
    lens_quality_score DOUBLE PRECISION,
    vlm_summary_pt TEXT,
    vlm_structured JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (inspection_id, seq_index)
);
CREATE INDEX IF NOT EXISTS idx_frames_inspection ON frames(inspection_id);
CREATE INDEX IF NOT EXISTS idx_frames_geom ON frames USING GIST(geom);

-- 3. Vistas retilíneas geradas a partir de cada esfera 360°
CREATE TABLE IF NOT EXISTS frame_views (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    frame_id UUID NOT NULL REFERENCES frames(id) ON DELETE CASCADE,
    view_type TEXT NOT NULL, -- 'front', 'rear', 'right', 'left'
    yaw_deg DOUBLE PRECISION NOT NULL,
    pitch_deg DOUBLE PRECISION NOT NULL,
    fov_deg DOUBLE PRECISION NOT NULL,
    width_px INTEGER NOT NULL,
    height_px INTEGER NOT NULL,
    image_path TEXT NOT NULL,
    depth_path TEXT,
    lens_blur_score DOUBLE PRECISION,
    UNIQUE (frame_id, view_type)
);
CREATE INDEX IF NOT EXISTS idx_frame_views_frame ON frame_views(frame_id);

-- 4. Ocorrências deduplicadas (padrão DNIT / CONTRAN)
CREATE TABLE IF NOT EXISTS occurrences (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    inspection_id UUID NOT NULL REFERENCES inspections(id) ON DELETE CASCADE,
    best_frame_id UUID REFERENCES frames(id) ON DELETE SET NULL,
    best_view_id UUID REFERENCES frame_views(id) ON DELETE SET NULL,
    category_group TEXT NOT NULL, -- 'pavimento', 'sinalizacao_vertical', 'sinalizacao_horizontal', 'drenagem', 'acostamento', 'seguranca_imediata'
    category_dnit TEXT NOT NULL,  -- ex: 'panela', 'trinca_jacare', 'remendo', 'placa_regulamentacao', 'objeto_caido'
    subcategory_code TEXT,        -- ex: 'P', 'J', 'R-19', 'A-18'
    severity TEXT NOT NULL DEFAULT 'medium', -- 'low', 'medium', 'high', 'critical'
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    geom GEOMETRY(Point, 4326) NOT NULL,
    km_offset_m DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    distance_m DOUBLE PRECISION,
    est_width_m DOUBLE PRECISION,
    est_length_m DOUBLE PRECISION,
    est_area_m2 DOUBLE PRECISION,
    bbox_norm JSONB,              -- [x1, y1, x2, y2] normalizado na best_view
    ocr_text TEXT,
    sign_condition TEXT,          -- 'integra', 'desbotada', 'danificada', 'torta', 'obstruida_vegetacao'
    description_pt TEXT,
    crop_path TEXT,
    annotated_path TEXT,
    evidence_frame_ids JSONB DEFAULT '[]'::jsonb,
    verified_by_vlm BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_occurrences_inspection ON occurrences(inspection_id);
CREATE INDEX IF NOT EXISTS idx_occurrences_geom ON occurrences USING GIST(geom);
CREATE INDEX IF NOT EXISTS idx_occurrences_category ON occurrences(category_group, category_dnit);
CREATE INDEX IF NOT EXISTS idx_occurrences_severity ON occurrences(severity);

-- 5. Segmentos homogêneos da rodovia (100 m e 1 km)
CREATE TABLE IF NOT EXISTS road_segments (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    inspection_id UUID NOT NULL REFERENCES inspections(id) ON DELETE CASCADE,
    scale_m INTEGER NOT NULL,     -- 100 ou 1000
    segment_index INTEGER NOT NULL,
    start_m DOUBLE PRECISION NOT NULL,
    end_m DOUBLE PRECISION NOT NULL,
    geom GEOMETRY(LineString, 4326) NOT NULL,
    metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
    condition_index DOUBLE PRECISION NOT NULL DEFAULT 100.0, -- 0..100 (100 = excelente)
    condition_label TEXT NOT NULL DEFAULT 'Bom',             -- Bom, Regular, Ruim, Péssimo
    critical_flags JSONB DEFAULT '[]'::jsonb,
    UNIQUE (inspection_id, scale_m, segment_index)
);
CREATE INDEX IF NOT EXISTS idx_road_segments_inspection ON road_segments(inspection_id, scale_m);
CREATE INDEX IF NOT EXISTS idx_road_segments_geom ON road_segments USING GIST(geom);

-- 6. Relatórios DNIT / TCU gerados
CREATE TABLE IF NOT EXISTS reports (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    inspection_id UUID NOT NULL REFERENCES inspections(id) ON DELETE CASCADE,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    model_used TEXT,
    summary_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    markdown_body TEXT,
    pdf_path TEXT,
    html_path TEXT,
    geojson_path TEXT,
    kml_path TEXT,
    csv_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_reports_inspection ON reports(inspection_id);

-- 7. Jobs de execução do pipeline
CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    inspection_id UUID NOT NULL REFERENCES inspections(id) ON DELETE CASCADE,
    current_stage TEXT NOT NULL DEFAULT 'queued',
    progress_pct DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'pending', -- pending, running, completed, failed
    error_message TEXT,
    logs_path TEXT,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_jobs_inspection ON jobs(inspection_id);
