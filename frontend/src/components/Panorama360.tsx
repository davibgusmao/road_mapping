import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { Maximize2, RotateCcw, ZoomIn, ZoomOut } from 'lucide-react';

interface Panorama360Props {
  src: string;
  caption?: string;
  heightClass?: string;
}

export function Panorama360({
  src,
  caption,
  heightClass = 'h-72',
}: Panorama360Props) {
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const mountRef = useRef<HTMLDivElement | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Estado interativo da câmera 360° (lon=0 aponta para a frente da pista na GoPro Max)
  const stateRef = useRef({
    isDown: false,
    startX: 0,
    startY: 0,
    lon: 180, // Na esfera invertida Three.js, 180° centraliza u=0.5 (frente da GoPro Max)
    lat: -3,
    startLon: 180,
    startLat: -3,
    fov: 75,
  });

  const resetView = () => {
    stateRef.current.lon = 180;
    stateRef.current.lat = -3;
    stateRef.current.fov = 75;
  };

  const adjustZoom = (delta: number) => {
    stateRef.current.fov = Math.max(35, Math.min(105, stateRef.current.fov + delta));
  };

  const toggleFullscreen = () => {
    if (!wrapperRef.current) return;
    if (document.fullscreenElement) {
      void document.exitFullscreen();
    } else {
      void wrapperRef.current.requestFullscreen();
    }
  };

  useEffect(() => {
    const container = mountRef.current;
    if (!container || !src) return;

    let disposed = false;
    let rafId = 0;
    let renderer: THREE.WebGLRenderer | null = null;
    let texture: THREE.Texture | null = null;
    let geometry: THREE.SphereGeometry | null = null;
    let material: THREE.MeshBasicMaterial | null = null;

    setLoading(true);
    setError(null);
    resetView();

    // Limpa qualquer canvas anterior (seguro em React StrictMode)
    container.innerHTML = '';

    const width = container.clientWidth || 640;
    const height = container.clientHeight || 360;

    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
    } catch (err) {
      setError(`WebGL indisponível no navegador: ${String(err)}`);
      setLoading(false);
      return;
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(width, height);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    container.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(75, width / height, 0.1, 1100);

    geometry = new THREE.SphereGeometry(500, 64, 40);
    // Inverte eixo X para visualizar pelo lado interno da esfera
    geometry.scale(-1, 1, 1);

    material = new THREE.MeshBasicMaterial({ color: 0x111827 });
    const mesh = new THREE.Mesh(geometry, material);
    scene.add(mesh);

    const maxTexSize = Math.min(renderer.capabilities.maxTextureSize || 4096, 4096);

    // Carrega imagem equiretangular com CORS anônimo e redimensiona com segurança se > maxTexSize
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      if (disposed || !renderer || !material) return;
      try {
        let source: HTMLImageElement | HTMLCanvasElement = img;
        if (img.naturalWidth > maxTexSize || img.naturalHeight > maxTexSize) {
          const scale = Math.min(maxTexSize / img.naturalWidth, maxTexSize / img.naturalHeight);
          const canvas = document.createElement('canvas');
          canvas.width = Math.round(img.naturalWidth * scale);
          canvas.height = Math.round(img.naturalHeight * scale);
          const ctx = canvas.getContext('2d');
          if (ctx) {
            ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
            source = canvas;
          }
        }
        texture = new THREE.Texture(source);
        texture.colorSpace = THREE.SRGBColorSpace;
        texture.minFilter = THREE.LinearFilter;
        texture.magFilter = THREE.LinearFilter;
        texture.generateMipmaps = false;
        texture.needsUpdate = true;

        material.color.setHex(0xffffff);
        material.map = texture;
        material.needsUpdate = true;
        setLoading(false);
      } catch (e) {
        setError(`Erro ao aplicar textura 360°: ${String(e)}`);
        setLoading(false);
      }
    };
    img.onerror = () => {
      if (disposed) return;
      setError(`Não foi possível carregar a imagem 360° (${src})`);
      setLoading(false);
    };
    img.src = src;

    // Controles de ponteiro (mouse e touch)
    const dom = renderer.domElement;
    dom.style.cursor = 'grab';

    const onPointerDown = (e: PointerEvent) => {
      stateRef.current.isDown = true;
      stateRef.current.startX = e.clientX;
      stateRef.current.startY = e.clientY;
      stateRef.current.startLon = stateRef.current.lon;
      stateRef.current.startLat = stateRef.current.lat;
      dom.style.cursor = 'grabbing';
      dom.setPointerCapture(e.pointerId);
    };

    const onPointerMove = (e: PointerEvent) => {
      if (!stateRef.current.isDown) return;
      const sensitivity = stateRef.current.fov / 420;
      stateRef.current.lon = (stateRef.current.startX - e.clientX) * sensitivity + stateRef.current.startLon;
      stateRef.current.lat = Math.max(
        -80,
        Math.min(80, (e.clientY - stateRef.current.startY) * sensitivity + stateRef.current.startLat)
      );
    };

    const onPointerUp = (e: PointerEvent) => {
      stateRef.current.isDown = false;
      dom.style.cursor = 'grab';
      try {
        dom.releasePointerCapture(e.pointerId);
      } catch {
        // ignore
      }
    };

    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      stateRef.current.fov = Math.max(35, Math.min(105, stateRef.current.fov + e.deltaY * 0.05));
    };

    dom.addEventListener('pointerdown', onPointerDown);
    dom.addEventListener('pointermove', onPointerMove);
    dom.addEventListener('pointerup', onPointerUp);
    dom.addEventListener('pointercancel', onPointerUp);
    dom.addEventListener('wheel', onWheel, { passive: false });

    const resizeObs = new ResizeObserver(() => {
      if (!renderer || !container) return;
      const w = container.clientWidth || 640;
      const h = container.clientHeight || 360;
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    });
    resizeObs.observe(container);

    const animate = () => {
      if (disposed || !renderer) return;
      rafId = requestAnimationFrame(animate);
      const st = stateRef.current;
      if (Math.abs(camera.fov - st.fov) > 0.05) {
        camera.fov = st.fov;
        camera.updateProjectionMatrix();
      }
      const phi = THREE.MathUtils.degToRad(90 - st.lat);
      const theta = THREE.MathUtils.degToRad(st.lon);
      camera.lookAt(
        500 * Math.sin(phi) * Math.cos(theta),
        500 * Math.cos(phi),
        500 * Math.sin(phi) * Math.sin(theta)
      );
      renderer.render(scene, camera);
    };
    animate();

    return () => {
      disposed = true;
      cancelAnimationFrame(rafId);
      resizeObs.disconnect();
      dom.removeEventListener('pointerdown', onPointerDown);
      dom.removeEventListener('pointermove', onPointerMove);
      dom.removeEventListener('pointerup', onPointerUp);
      dom.removeEventListener('pointercancel', onPointerUp);
      dom.removeEventListener('wheel', onWheel);
      texture?.dispose();
      geometry?.dispose();
      material?.dispose();
      renderer?.dispose();
      container.innerHTML = '';
    };
  }, [src]);

  return (
    <div
      ref={wrapperRef}
      className={`relative w-full ${heightClass} rounded-xl overflow-hidden border border-slate-700 bg-slate-950 select-none`}
    >
      <div ref={mountRef} className="h-full w-full" />

      {loading && !error && (
        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center bg-slate-950/80 text-xs text-slate-300 gap-2">
          <div className="h-6 w-6 animate-spin rounded-full border-2 border-blue-500 border-t-transparent" />
          <span>Carregando panorama 360° (5760×2880)...</span>
        </div>
      )}

      {error && (
        <div className="absolute inset-0 flex flex-col items-center justify-center bg-slate-950/90 p-4 text-center text-xs text-red-300 gap-2">
          <span>{error}</span>
          <a
            href={src}
            target="_blank"
            rel="noreferrer"
            className="rounded-lg bg-slate-800 px-3 py-1.5 text-slate-200 underline hover:bg-slate-700"
          >
            Abrir imagem original em nova aba
          </a>
        </div>
      )}

      {/* Controles flutuantes */}
      <div className="absolute top-2.5 right-2.5 flex items-center gap-1 rounded-lg border border-slate-700/80 bg-slate-900/85 p-1 backdrop-blur">
        <button
          type="button"
          onClick={() => adjustZoom(-12)}
          title="Aproximar"
          className="rounded p-1 text-slate-200 hover:bg-slate-700"
        >
          <ZoomIn className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={() => adjustZoom(12)}
          title="Afastar"
          className="rounded p-1 text-slate-200 hover:bg-slate-700"
        >
          <ZoomOut className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={resetView}
          title="Centralizar na pista"
          className="rounded p-1 text-slate-200 hover:bg-slate-700"
        >
          <RotateCcw className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={toggleFullscreen}
          title="Tela cheia"
          className="rounded p-1 text-slate-200 hover:bg-slate-700"
        >
          <Maximize2 className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* Legenda inferior */}
      <div className="pointer-events-none absolute bottom-2 left-2.5 rounded-md bg-slate-950/75 px-2.5 py-1 text-[10px] text-slate-300 backdrop-blur">
        {caption || '360° GoPro Max'} · Arraste para girar · Scroll para zoom
      </div>
    </div>
  );
}
