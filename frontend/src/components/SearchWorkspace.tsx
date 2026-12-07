import { useEffect, useState } from 'react';
import { Image as ImageIcon, MapPin, Search, Sparkles, Upload } from 'lucide-react';
import { api, mediaUrl } from '../api';
import type { InspectionSummary, SearchHit } from '../types';

interface SearchWorkspaceProps {
  inspection: InspectionSummary;
  initialSimilar: { pointId: string; collection: 'occurrences' | 'frames' } | null;
  onConsumeInitialSimilar: () => void;
  onOpenOnMap: (target: { occurrenceId?: string; frameId?: string }) => void;
}

const EXAMPLE_QUERIES = [
  'placa regulamentacao 80',
  'trinca isolada pavimento',
  'objeto caido pista',
  'OCC-0023',
  'high',
];

export function SearchWorkspace({
  inspection,
  initialSimilar,
  onConsumeInitialSimilar,
  onOpenOnMap,
}: SearchWorkspaceProps) {
  const [mode, setMode] = useState<'text' | 'similar'>('text');
  const [collection, setCollection] = useState<'occurrences' | 'frames'>('occurrences');
  const [query, setQuery] = useState('');
  const [categoryGroup, setCategoryGroup] = useState('');
  const [severity, setSeverity] = useState('');
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [loading, setLoading] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string>('');
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);

  const runTextSearch = async (customQuery?: string) => {
    const q = (customQuery ?? query).trim();
    if (!q) return;
    setLoading(true);
    setStatusMsg('');
    try {
      const res = await api.searchText({
        query: q,
        collection,
        limit: 12,
        inspection_id: inspection.id,
        category_group: categoryGroup || undefined,
        severity: severity || undefined,
      });
      setHits(res.items);
      setStatusMsg(`Busca híbrida (BGE-M3 + Esparso RRF): ${res.items.length} resultado(s) para "${q}"`);
    } catch (err) {
      setStatusMsg(`Erro na busca: ${String(err)}`);
    } finally {
      setLoading(false);
    }
  };

  const runSimilarById = async (pointId: string, col: 'occurrences' | 'frames') => {
    setMode('similar');
    setCollection(col);
    setPreviewUrl(null);
    setLoading(true);
    setStatusMsg('');
    try {
      const res = await api.searchSimilarById({
        point_id: pointId,
        collection: col,
        limit: 12,
        inspection_id: inspection.id,
      });
      setHits(res.items);
      setStatusMsg(`Semelhança visual (SigLIP 2): ${res.items.length} itens mais parecidos`);
    } catch (err) {
      setStatusMsg(`Erro na busca visual: ${String(err)}`);
    } finally {
      setLoading(false);
    }
  };

  const handleFileUpload = async (file: File) => {
    setMode('similar');
    setPreviewUrl(URL.createObjectURL(file));
    setLoading(true);
    setStatusMsg('');
    try {
      const res = await api.searchSimilarByUpload(file, collection, inspection.id);
      setHits(res.items);
      setStatusMsg(`Semelhança visual por imagem enviada (${file.name}): ${res.items.length} resultado(s)`);
    } catch (err) {
      setStatusMsg(`Erro no upload visual: ${String(err)}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (initialSimilar) {
      void runSimilarById(initialSimilar.pointId, initialSimilar.collection);
      onConsumeInitialSimilar();
    }
  }, [initialSimilar]);

  return (
    <div className="mx-auto flex h-full max-w-6xl flex-col overflow-hidden p-5 gap-4">
      {/* Cabeçalho e controles de busca */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-5 shadow-xl space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-lg font-bold text-white flex items-center gap-2">
              <Sparkles className="h-5 w-5 text-blue-400" />
              Busca Multimodal Qdrant (Textual PT-BR + OCR + Semelhança Visual)
            </h2>
            <p className="text-xs text-slate-400">
              Combine busca semântica densa (BGE-M3), códigos/OCR exatos (esparso RRF) e semelhança visual (SigLIP 2).
            </p>
          </div>
          <div className="flex rounded-xl border border-slate-700 bg-slate-950 p-1 text-xs">
            <button
              onClick={() => setMode('text')}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition ${
                mode === 'text' ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-white'
              }`}
            >
              <Search className="h-3.5 w-3.5" /> Busca Textual
            </button>
            <button
              onClick={() => setMode('similar')}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition ${
                mode === 'similar' ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-white'
              }`}
            >
              <ImageIcon className="h-3.5 w-3.5" /> Semelhança Visual
            </button>
          </div>
        </div>

        {/* Seletor de coleção + filtros */}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-slate-400">Alvo:</span>
          <select
            value={collection}
            onChange={(e) => setCollection(e.target.value as 'occurrences' | 'frames')}
            className="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-slate-200"
          >
            <option value="occurrences">Ocorrências Auditadas (placas, defeitos, objetos)</option>
            <option value="frames">Frames / Cenas Completas (análise textual VLM)</option>
          </select>

          {collection === 'occurrences' && mode === 'text' && (
            <>
              <select
                value={categoryGroup}
                onChange={(e) => setCategoryGroup(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-slate-200"
              >
                <option value="">Todas categorias</option>
                <option value="sinalizacao_vertical">Sinalização Vertical</option>
                <option value="seguranca_imediata">Segurança Imediata</option>
                <option value="pavimento">Pavimento</option>
              </select>

              <select
                value={severity}
                onChange={(e) => setSeverity(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-slate-200"
              >
                <option value="">Todas severidades</option>
                <option value="critical">Crítica</option>
                <option value="high">Alta</option>
                <option value="medium">Média</option>
                <option value="low">Baixa</option>
              </select>
            </>
          )}
        </div>

        {mode === 'text' ? (
          <div className="space-y-3">
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void runTextSearch();
              }}
              className="flex gap-2"
            >
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Ex.: placa hotel 1,5 km, limite 80, objeto caído, pista molhada..."
                className="flex-1 rounded-xl border border-slate-700 bg-slate-950 px-4 py-2.5 text-sm text-white placeholder-slate-500 outline-none focus:border-blue-500"
              />
              <button
                type="submit"
                disabled={loading}
                className="rounded-xl bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-blue-500 disabled:opacity-50"
              >
                {loading ? 'Buscando...' : 'Buscar'}
              </button>
            </form>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] text-slate-500">Exemplos:</span>
              {EXAMPLE_QUERIES.map((ex) => (
                <button
                  key={ex}
                  type="button"
                  onClick={() => {
                    setQuery(ex);
                    void runTextSearch(ex);
                  }}
                  className="rounded-full border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-[11px] text-slate-300 hover:border-blue-500 hover:text-white transition"
                >
                  {ex}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-4">
            <label className="flex flex-1 cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-700 bg-slate-950/70 p-6 text-center hover:border-blue-500 transition">
              <Upload className="h-6 w-6 text-blue-400 mb-2" />
              <span className="text-sm font-medium text-slate-200">
                Envie uma foto de referência (placa, defeito ou trecho)
              </span>
              <span className="text-xs text-slate-400 mt-1">
                O servidor codifica a imagem com SigLIP 2 e busca os registros visualmente mais próximos no Qdrant
              </span>
              <input
                type="file"
                accept="image/*"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void handleFileUpload(f);
                }}
              />
            </label>
            {previewUrl && (
              <div className="w-40 overflow-hidden rounded-xl border border-slate-700 bg-black">
                <img src={previewUrl} alt="Referência" className="h-28 w-full object-cover" />
                <div className="p-1.5 text-center text-[10px] text-slate-400">Imagem de consulta</div>
              </div>
            )}
          </div>
        )}
      </div>

      {statusMsg && (
        <div className="text-xs text-slate-300 px-1 flex items-center justify-between">
          <span>{statusMsg}</span>
        </div>
      )}

      {/* Grade de resultados */}
      <div className="flex-1 overflow-y-auto pr-1">
        {loading ? (
          <div className="py-16 text-center text-sm text-slate-400">
            Consultando Qdrant (BGE-M3 / SigLIP 2)...
          </div>
        ) : hits.length === 0 ? (
          <div className="py-16 text-center text-sm text-slate-500">
            Digite uma busca textual, clique num exemplo acima ou envie uma imagem de referência.
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {hits.map((hit) => {
              const isOcc = Boolean(hit.occ_code);
              const thumb = isOcc ? hit.crop_url || hit.annotated_url : hit.front_url;
              return (
                <div
                  key={hit.id}
                  className="flex flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-900 shadow-lg"
                >
                  <div className="relative h-44 bg-black">
                    {thumb ? (
                      <img
                        src={mediaUrl(thumb)}
                        alt={hit.occ_code || hit.filename || 'Resultado'}
                        className="h-full w-full object-cover"
                      />
                    ) : (
                      <div className="flex h-full items-center justify-center text-xs text-slate-500">
                        Sem imagem
                      </div>
                    )}
                    <div className="absolute top-2 right-2 rounded-full bg-slate-950/85 px-2.5 py-0.5 text-[11px] font-bold text-blue-300 border border-blue-500/40">
                      score {hit.score.toFixed(3)}
                    </div>
                  </div>
                  <div className="flex flex-1 flex-col p-3.5 space-y-2 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-white">
                        {hit.occ_code || hit.filename}
                      </span>
                      <span className="text-slate-400">
                        KM {((hit.km_offset_m || 0) / 1000).toFixed(3)}
                      </span>
                    </div>
                    {hit.ocr_text && (
                      <div className="rounded bg-blue-500/15 px-2 py-1 font-mono text-[11px] text-blue-200 border border-blue-500/30">
                        OCR: {hit.ocr_text}
                      </div>
                    )}
                    <p className="flex-1 text-slate-300 line-clamp-3 leading-relaxed">
                      {hit.description_pt || hit.vlm_summary_pt || '—'}
                    </p>
                    <div className="flex gap-2 pt-2 border-t border-slate-800">
                      <button
                        onClick={() =>
                          onOpenOnMap(isOcc ? { occurrenceId: hit.id } : { frameId: hit.id })
                        }
                        className="flex flex-1 items-center justify-center gap-1 rounded-lg bg-slate-800 py-1.5 font-medium text-slate-200 hover:bg-slate-700"
                      >
                        <MapPin className="h-3.5 w-3.5 text-emerald-400" /> Ver no Mapa
                      </button>
                      <button
                        onClick={() => void runSimilarById(hit.id, isOcc ? 'occurrences' : 'frames')}
                        className="flex flex-1 items-center justify-center gap-1 rounded-lg bg-blue-600/20 py-1.5 font-medium text-blue-300 border border-blue-500/30 hover:bg-blue-600/30"
                      >
                        <ImageIcon className="h-3.5 w-3.5" /> Parecidos
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
