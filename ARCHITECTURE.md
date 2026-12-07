# Arquitetura do Sistema — Análise Inteligente de Rodovias Brasileiras (Padrão DNIT / TCU)

> Documento de planejamento arquitetural. Serve como especificação técnica antes da implementação do código, sincronizado entre o **Mac Mini M4** e o **Servidor GPU Linux**.

---

## 1. Visão Geral e Objetivos

Sistema modular para inspeção automatizada de rodovias brasileiras a partir de capturas **360° georreferenciadas** (fotos timelapse equiretangulares da GoPro Max ou vídeos 360°), focado em:

1. **Detecção, segmentação e georreferenciamento** de defeitos de pavimento, sinalização vertical e horizontal, meio-fio/drenagem, defensas, acostamento/faixa de domínio e objetos caídos na pista.
2. **Medição geométrica estimada** (distância, largura/área em `m²` e projeção da coordenada GPS real de cada ocorrência).
3. **Leitura OCR e classificação CONTRAN/CTB** das placas de sinalização + estado físico de conservação.
4. **Análise textual estruturada por imagem/ponto** (incluindo avaliação climática e qualidade de captura).
5. **Mapa interativo georreferenciado**, com camadas por categoria, severidade por segmento e visualizador 360° + vistas retilíneas.
6. **Busca textual híbrida (semântica PT-BR + exata/OCR) e busca visual por semelhança** (cenas e recortes de ocorrências) com filtros espaciais.
7. **Relatório técnico e executivo auditável (DNIT / TCU)** com cadeia de evidências rastreável e exportação em **PDF/HTML** + **GeoJSON/KML/CSV** (compatível com QGIS e Google Earth).

---

## 2. Topologia de Infraestrutura e Ambientes

O código-fonte será mantido **sincronizado nos dois ambientes** (monorepo versionado em Git / rsync) com separação clara de papéis:

| Ambiente | Hardware Confirmado | Responsabilidades |
| :--- | :--- | :--- |
| **Servidor Linux** (`192.168.31.98`) | Ubuntu Linux, **RTX 4070 Ti SUPER (16 GB VRAM)**, **61 GiB RAM**, **793 GB NVMe livres** | • Pipeline Batch de IA (todos os estágios GPU/CPU)<br>• **Backend API (FastAPI)** (porta `8000`)<br>• **PostgreSQL + PostGIS** (Docker Compose)<br>• **Qdrant** (Docker Compose)<br>• Armazenamento de mídia (originais 360°, vistas retilíneas, crops, mapas de profundidade, relatórios PDF) |
| **Mac Mini M4** (Local) | Apple M4, **16 GB RAM**, macOS | • **Servidor de Frontend Web** (porta `3000`, consumindo `http://192.168.31.98:8000`)<br>• Desenvolvimento, versionamento Git e acesso via navegador |

> **Princípio de Gestão de VRAM (16 GB):** Como o processamento é offline em lote, o pipeline executa em **estágios sequenciais (*Load → Batch → Save → Unload*)**. Cada estágio carrega apenas o modelo necessário na RTX 4070 Ti SUPER, processa todo o lote, persiste o estado intermediário em disco/PostGIS e libera 100% da VRAM antes do estágio seguinte.

---

## 3. Estrutura Planejada do Monorepo

```text
Road_mapping/
├── ARCHITECTURE.md            # Este documento de arquitetura
├── infra/
│   └── docker-compose.yml     # PostgreSQL+PostGIS e Qdrant (no servidor Linux)
├── pipeline/                  # Processamento batch offline (Python + PyTorch + vLLM)
│   ├── stages/
│   │   ├── s1_ingest_360.py   # EXIF/GPMF, heading GPS, 4 vistas retilíneas + ego-mask
│   │   ├── s2_detect_seg.py   # Detectores viários (YOLO/RDD) + OpenVocab + SAM 2
│   │   ├── s3_depth_geo.py    # Depth Anything V2 Metric + plano da via + projeção GPS
│   │   ├── s4_dedup.py        # Deduplicação geoespacial + similaridade visual + best-shot
│   │   ├── s5_vlm_ocr.py      # Análise VLM (PT-BR/clima/severidade) + OCR placas
│   │   ├── s6_index.py        # Persistência PostGIS + embeddings SigLIP 2 / BGE-M3 → Qdrant
│   │   └── s7_report.py       # Agregação determinística DNIT (100m/1km) + síntese LLM + PDF
│   └── benchmarks/            # Scripts de validação (ex.: Nemotron/Cosmos vs Qwen-VL)
├── backend/                   # API REST FastAPI (rodando no servidor Linux)
│   ├── app/
│   │   ├── main.py            # App FastAPI + CORS para o Mac Mini M4
│   │   ├── core/              # Configurações, conexões PostGIS, Qdrant e Storage
│   │   ├── models/            # Schemas Pydantic e ORM/SQLAlchemy + GeoAlchemy2
│   │   ├── routers/           # Rotas: inspections, map, frames, occurrences, search, reports, jobs
│   │   └── services/          # Lógica de busca híbrida, GeoJSON, relatórios e mídia
├── frontend/                  # Aplicação Web (rodando no Mac Mini M4)
│   └── src/
│       ├── pages/             # Mapa, Busca, Explorador 360°/Vistas, Relatórios DNIT/TCU
│       └── components/        # MapLibre GL, Photo Sphere Viewer, filtros, caderno fotográfico
└── data/                      # Armazenamento local/servidor (fora do Git)
    ├── raw/                   # Capturas originais (ex.: 360_080/)
    ├── processed/             # Vistas retilíneas, crops, máscaras, depth maps
    └── reports/               # PDFs, HTMLs, GeoJSON, KML, CSV gerados
```

---

## 4. Pipeline Batch em 7 Estágios (Calibrado para GoPro Max 360°)

Baseado na inspeção dos dados reais em `360_080/` (37 fotos GoPro Max `5760 × 2880 px`, timelapse 2s, espaçamento até ~48 m a ~85 km/h, GPS sem bússola, ventosa no teto ocupando os ~35% inferiores, gotas de chuva na lente):

### Estágio 1 — Ingestão 360°, Telemetria e Projeção Multi-View *(CPU)*
- Suporta tanto **sequência de JPGs 360°** (EXIF/XMP GPano) quanto **vídeo 360°** (GPMF/amostragem espacial a cada 3–5 m).
- Extrai `lat`, `lon`, `altitude`, `timestamp`, calcula distância acumulada (`km_relativo`), velocidade estimada e **azimute/heading** suavizado pelo vetor GPS entre pontos consecutivos (tratando trechos parados/lentos).
- Projeta cada esfera equiretangular estabilizada em **4 câmeras virtuais retilíneas** com matriz intrínseca `K` exatamente conhecida:
  1. **Frontal (`yaw = 0°`, leve pitch negativo)**: pavimento à frente (~5–30 m), faixas, objetos caídos.
  2. **Traseira (`yaw = 180°`, leve pitch negativo)**: pavimento recém-percorrido (~5–30 m) — garante cobertura contínua nos ~48 m entre fotos timelapse e compensa gotas em uma das lentes da GoPro Max.
  3. **Lateral Direita (`yaw = +45°`)**: placas de sinalização vertical, acostamento, meio-fio, drenagem, vegetação/roçada.
  4. **Lateral Esquerda (`yaw = -45°`)**: placas à esquerda, canteiro central, defensas metálicas, meio-fio esquerdo.
- Aplica **máscara fixa do veículo (*ego-vehicle mask*)** removendo o teto branco e a ventosa tripla de todas as vistas.

### Estágio 2 — Detecção e Segmentação Híbrida *(GPU ~3–5 GB VRAM)*
- **Camada Especialista (Pavimento & Infraestrutura)**: detector rápido (YOLO11 / RT-DETR) com pesos voltados a defeitos viários (ex.: RDD2022 + placas) para panelas, trincas longitudinais/transversais/jacaré, remendos e sinalização.
- **Camada Open-Vocabulary + Máscara**: Grounding DINO / Florence-2 + **SAM 2** para:
  - Capturar anomalias fora de classes fechadas (**objetos caídos**: pneus, galhos, animais, cargas, cones; erosão de acostamento; drenagem obstruída; defensas danificadas).
  - Gerar **máscaras precisas de pixels** dos defeitos de pavimento para cálculo de área (`m²`).

### Estágio 3 — Profundidade Métrica e Geometria 3D *(GPU ~3–4 GB VRAM)*
- **Depth Anything V2 Metric (Large)** nas vistas retilíneas.
- **Geometria Combinada**:
  - Para defeitos **no plano do solo** (panelas, trincas, remendos, meio-fio, objetos no chão): combina profundidade métrica com projeção no plano da via usando a matriz `K` da câmera virtual + altura calibrada da GoPro no teto (~1,7 m) → estimativa estável de largura/comprimento/área (`m²`) e distância.
  - Para objetos **fora do plano do solo** (placas, obstáculos altos): usa a profundidade métrica + `heading_veiculo + yaw_vista` para projetar a coordenada real `(lat_obj, lon_obj)` no mapa.

### Estágio 4 — Deduplicação Espaço-Temporal e *Best-Shot* *(CPU — 61 GB RAM)*
- Agrupa detecções que representam o **mesmo objeto físico** visto em múltiplos frames/vistas (ex.: vista frontal da foto `N` e vista traseira da foto `N+1`, ou fotos consecutivas em baixa velocidade).
- Critérios combinados: distância geoespacial projetada (`ST_DWithin` por classe) + similaridade visual/OCR.
- Elege o **melhor frame (*best-shot*)** (maior resolução do recorte, menor distância, menor presença de gotas/blur) como evidência principal da ocorrência.

### Estágio 5 — Análise VLM + OCR Especializado *(GPU ~10–14 GB VRAM via vLLM)*
- **Benchmark inicial na Fase 1** em amostras reais de `360_080/` comparando:
  - **NVIDIA Cosmos-Reason1-7B** ou **NVIDIA Nemotron Nano VL (8B/9B)** (Physical AI / direção), vs.
  - **Qwen2.5-VL-7B-Instruct** (alta acurácia em português, leitura de placas complexas e grounding).
- **Duas frentes de execução**:
  1. **Análise de Cena por Ponto**: gera JSON estruturado + descrição em português do estado do pavimento, sinalização horizontal/vertical, acostamento, drenagem, vegetação, objetos na pista e **condição climática/qualidade da lente** (*pista molhada, gotas na lente, visibilidade*).
  2. **Refino de Ocorrências (*Best-Shots*)**:
     - **Placas**: **PaddleOCR** + VLM no recorte → texto transcrito, código **CONTRAN/CTB** (`R-19`, `A-18`, Indicação, Marco KM) e estado físico (*íntegra, desbotada, torta, obstruída por vegetação*).
     - **Defeitos/Objetos**: valida falso positivo (descartando gotas desfocadas ou reflexos de água no asfalto) e atribui severidade contextual (Baixa / Média / Alta / Crítica).

### Estágio 6 — Persistência PostGIS e Indexação Híbrida no Qdrant *(GPU ~3 GB VRAM)*
- Persiste registros estruturados e geometrias no **PostgreSQL + PostGIS** (*source of truth*).
- Gera embeddings e indexa no **Qdrant** com **Named Vectors**:
  - **Visual/Multimodal**: **SigLIP 2** (embedding da cena completa + embedding do crop de cada ocorrência) → busca por semelhança visual e busca texto→imagem.
  - **Textual PT-BR + Esparso**: **BGE-M3** → vetor denso multilíngue (busca semântica em português) + vetor esparso lexical (busca exata por códigos `"R-19"`, `"BR-020"`, `"KM"`, `"80 km/h"`).

### Estágio 7 — Agregação DNIT e Geração do Relatório TCU *(SQL + GPU ~10–13 GB VRAM)*
- **100% Determinístico (PostGIS/Python)**:
  - Segmenta a rodovia em trechos homogêneos de **100 m** (detalhe no mapa) e consolidação por **1 km**.
  - Calcula contagens exatas por classe DNIT, densidade por km, área degradada estimada (`m²`), inventário de placas com falhas, alertas de risco imediato e **Índice de Condição Estimado (LVC-AI / Proxy de Severidade)**.
- **Síntese Técnica (LLM Local — ex.: Qwen2.5/3-14B Q4/AWQ cabendo 100% nos 16 GB VRAM)**:
  - Recebe exclusivamente os JSONs agregados do PostGIS + amostras de evidências verificadas.
  - Redige diagnóstico executivo, análise por segmento crítico, recomendações priorizadas de manutenção e nota metodológica transparente (deixando claro o escopo óptico LVC-AI vs. IGG normativo com treliça/perfilômetro).
  - Verificação automática garantindo que nenhum número citado diverge do banco PostGIS.
- **Exportação**: Relatório **PDF/HTML** com mapa de calor e caderno fotográfico automático + **GeoJSON / KML / CSV** das ocorrências e segmentos.

---

## 5. Modelagem de Dados

### 5.1 PostgreSQL + PostGIS (Fonte da Verdade)

- **`inspections`**: `id`, `name`, `highway_code` (ex. SNV/BR), `captured_at`, `camera_model`, `camera_height_m`, `total_length_m`, `weather_summary`, `status`, `created_at`.
- **`frames`**: `id`, `inspection_id`, `seq_index`, `filename`, `captured_at`, `geom (POINT, 4326)`, `altitude_m`, `heading_deg`, `speed_kmh`, `km_offset_m`, `raw_360_path`, `weather_flags (JSONB)`, `lens_quality_score`, `vlm_summary_pt`, `vlm_structured (JSONB)`.
- **`frame_views`**: `id`, `frame_id`, `view_type` (`front`, `rear`, `right`, `left`), `yaw_deg`, `pitch_deg`, `fov_deg`, `image_path`, `depth_path`.
- **`occurrences`** *(entidade deduplicada)*:
  - `id`, `inspection_id`, `best_frame_id`, `best_view_id`, `category_dnit`, `subcategory_code` (ex.: `P`, `J`, `R-19`), `severity` (`low|medium|high|critical`), `confidence`, `geom (POINT, 4326)`, `km_offset_m`, `distance_m`, `est_width_m`, `est_length_m`, `est_area_m2`, `ocr_text`, `sign_condition`, `description_pt`, `crop_path`, `annotated_path`, `evidence_frame_ids (JSONB)`, `verified_by_vlm (BOOL)`.
- **`road_segments`** *(janelas de 100 m e 1 km)*:
  - `id`, `inspection_id`, `scale_m` (`100` ou `1000`), `start_m`, `end_m`, `geom (LINESTRING, 4326)`, `metrics (JSONB)` (contagens e áreas exatas por classe), `condition_index` (`0–100`), `condition_label` (`Bom|Regular|Ruim|Péssimo`), `critical_flags (JSONB)`.
- **`reports`**: `id`, `inspection_id`, `generated_at`, `model_used`, `summary_json`, `markdown_body`, `pdf_path`, `html_path`, `geojson_path`, `csv_path`.
- **`jobs`**: `id`, `inspection_id`, `current_stage`, `progress_pct`, `status`, `logs_path`, `started_at`, `finished_at`.

### 5.2 Qdrant (Busca Híbrida e Semelhança)

Duas coleções principais, ambas com payload geoespacial (`location: {lat, lon}`) indexado para filtros por raio/bounding box:

1. **`frames`**
   - Named vectors:
     - `visual_front` (SigLIP 2 — vista frontal)
     - `text_dense` (BGE-M3 — análise textual PT-BR do frame)
     - `text_sparse` (BGE-M3 — léxico exato)
   - Payload: `inspection_id`, `frame_id`, `km_offset_m`, `weather_flags`, `has_critical`, `location`.
2. **`occurrences`**
   - Named vectors:
     - `crop_visual` (SigLIP 2 — recorte da placa/defeito/objeto)
     - `text_dense` (BGE-M3 — descrição + classe DNIT + OCR)
     - `text_sparse` (BGE-M3 — texto OCR e códigos CTB/DNIT exatos)
   - Payload: `inspection_id`, `occurrence_id`, `category_dnit`, `subcategory_code`, `severity`, `est_area_m2`, `ocr_text`, `km_offset_m`, `location`.

---

## 6. Taxonomia Oficial (DNIT / CONTRAN)

| Grupo | Classes Principais | Referência |
| :--- | :--- | :--- |
| **Pavimento** | Panela/Buraco (`P`), Trinca Isolada (`FI/TL/TT`), Trinca Couro de Jacaré (`J`), Trinca em Bloco (`TB`), Remendo (`R`), Afundamento de Trilha de Roda (`ATR`), Desgaste/Desagregação (`D`), Exsudação (`EX`) | DNIT 005/2003-TER & DNIT 008/2003-PRO (LVC) |
| **Sinalização Vertical** | Regulamentação (`R-*`), Advertência (`A-*`), Indicação/Orientação (`I-*`), Marco Quilométrico (`MK`) + Estado (*íntegra, desbotada, danificada, torta, obstruída por vegetação*) | Manuais CONTRAN / CTB |
| **Sinalização Horizontal** | Faixa de eixo, Faixa de bordo, Pintura desgastada/apagada, Tachas/tachões ausentes | CONTRAN Vol. IV |
| **Drenagem e Elementos** | Meio-fio/guia (íntegro/quebrado), Sarjeta/canaleta (obstruída/assoreada), Defensa metálica (*guard-rail*) danificada | Manuais DNIT |
| **Acostamento e Faixa de Domínio** | Degrau pista-acostamento, Erosão/voçoroca, Vegetação invadindo pista/sinalização (roçada pendente) | DNIT Conservação |
| **Segurança Imediata** | Objetos caídos na pista (pneus, galhos, cargas, animais, cones/barreiras irregulares) | Alerta Crítico |

---

## 7. Contratos da API Backend (FastAPI — Servidor Linux)

Todo o backend é servido via **FastAPI** com CORS liberado para o frontend no Mac Mini M4:

- **Inspeções & Pipeline**:
  - `POST /api/inspections` — registra nova inspeção e dispara pipeline offline em background.
  - `GET /api/inspections` / `GET /api/inspections/{id}` — lista e detalha metadados e progresso dos estágios (`jobs`).
- **Mapa & Geoespacial (GeoJSON)**:
  - `GET /api/inspections/{id}/map/segments?scale=100` — `FeatureCollection` de `LineString` coloridos pelo índice de condição.
  - `GET /api/inspections/{id}/map/occurrences` — `FeatureCollection` de `Point` com filtros (`category`, `severity`, `bbox`, `km_min`, `km_max`).
  - `GET /api/inspections/{id}/map/frames` — pontos de captura 360° ao longo da trajetória.
- **Frames, Vistas & Ocorrências**:
  - `GET /api/frames/{id}` — análise textual completa, metadados climáticos, links para imagem 360° e as 4 vistas retilíneas.
  - `GET /api/occurrences/{id}` — detalhes DNIT, medidas estimadas, OCR, foto anotada, crop e lista de frames de evidência.
  - `GET /media/...` — serviço autenticado/otimizado de imagens 360°, vistas retilíneas, crops e relatórios.
- **Busca Multimodal (Qdrant)**:
  - `POST /api/search/text` — busca híbrida (denso PT-BR + esparso OCR/códigos + RRF) com filtros estruturados e geoespaciais (`lat, lon, radius_m`).
  - `POST /api/search/similar` — busca por semelhança visual a partir de um `occurrence_id` / `frame_id` existente ou upload de imagem externa.
- **Relatórios DNIT / TCU**:
  - `POST /api/inspections/{id}/reports/generate` — dispara geração determinística + síntese LLM.
  - `GET /api/reports/{id}` — retorna JSON estruturado + markdown + links de download (`PDF`, `HTML`, `GeoJSON`, `KML`, `CSV`).

---

## 8. Arquitetura do Frontend Web (Mac Mini M4)

Aplicação web rodando no **Mac Mini M4** conectada à API FastAPI em `http://192.168.31.98:8000`:

1. **Mapa Interativo (MapLibre GL JS)**:
   - Mapa base satélite/OSM, traçado colorido por severidade a cada 100 m e camadas ligáveis por grupo DNIT.
   - Drawer lateral ao clicar em qualquer ocorrência ou ponto GPS com: **visualizador 360° interativo** (Photo Sphere Viewer), abas das 4 vistas retilíneas anotadas, recorte ampliado (*crop*), métricas estimadas, texto OCR e análise textual completa.
2. **Central de Busca Híbrida e Semelhança**:
   - Barra de busca textual PT-BR/OCR + upload de foto ou botão **"Buscar parecidos"** em qualquer card de ocorrência.
   - Filtros por categoria DNIT, severidade, área mínima e filtro geográfico direto no mapa.
3. **Explorador Sequencial da Rodovia**:
   - Navegação ponto a ponto ao longo do trecho exibindo imagem + detecções + análise textual do VLM lado a lado.
4. **Painel de Relatório DNIT / TCU**:
   - Visualização executiva com gráficos por km, tabela de trechos críticos, caderno fotográfico auditável (cada item clicável volta ao ponto exato no mapa) e botões de exportação (**PDF, GeoJSON, KML, CSV**).

---

## 9. Plano de Execução Incremental (4 Fases)

Usando o trecho real de **37 fotos (~1,35 km)** em `360_080/` como laboratório de validação:

- **Fase 1 — Infraestrutura, Ingestão 360° e Benchmark de VLMs**
  - Configurar chave SSH (e verificar/instalar Docker no servidor Linux) + subir **PostGIS** e **Qdrant**.
  - Implementar Estágio 1 (leitura EXIF/GPS, cálculo de heading, projeção das 4 vistas retilíneas + máscara do teto).
  - Rodar benchmark comparativo de VLMs (**NVIDIA Nemotron/Cosmos** vs **Qwen2.5-VL-7B**) em 5–10 frames reais de `360_080/` para definir o modelo oficial com base em qualidade real em PT-BR, OCR e resistência a gotas de chuva.
- **Fase 2 — Pipeline Completo de Visão, Depth, Deduplicação e Indexação**
  - Implementar Estágios 2 a 6 (detecção/segmentação, Depth Anything V2 + projeção GPS, deduplicação espaço-temporal, VLM + PaddleOCR, embeddings SigLIP 2 + BGE-M3) populando PostGIS e Qdrant com os 1,35 km reais.
- **Fase 3 — Backend FastAPI, Buscas e Relatório DNIT / TCU**
  - Construir a API FastAPI completa no servidor Linux (mapa GeoJSON, busca textual híbrida, busca por semelhança visual, mídia).
  - Implementar Estágio 7 (agregação determinística 100 m/1 km + LLM local + exportação PDF/HTML + GeoJSON/KML/CSV auditáveis).
- **Fase 4 — Frontend Web no Mac Mini M4**
  - Desenvolver e subir o servidor de frontend no Mac Mini M4 conectado à API FastAPI do servidor Linux (Mapa MapLibre GL + Visualizador 360° + Busca Multimodal + Painel de Relatório DNIT/TCU).
