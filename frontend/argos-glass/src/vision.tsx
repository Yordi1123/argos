import { useCallback, useEffect, useRef, useState } from 'react';
import { api, type DeteccionPlaca, type EscenaVision, type EstadoVision, type PasoAgente } from './api';
import { Glass, Icon, PlateTag } from './components';
import { useInterval } from './hooks';
import './vision.css';

const LIMITE_DIRECTO_BYTES = 650_000;
const LADO_MAX_PX = 1600;

const DIAGNOSTICO_UI: Record<string, string> = {
  LECTURA_CONFIABLE: 'Lectura estándar confiable',
  RECUPERADO_BAJA_LUZ: 'Recuperado · baja iluminación',
  RECUPERADO_CONTRALUZ: 'Recuperado · contraluz',
  RECUPERADO_RESTAURACION_ROI: 'Recuperado · restauración de recorte',
  RECUPERADO_MULTIESCALA: 'Recuperado · búsqueda multiescala',
  RECUPERADO_FOTO_ALTERNATIVA: 'Recuperado · fotograma secundario',
  RECUPERADO_OCR_ESCENA: 'Recuperado · detección de texto (DBNet+OCR)',
  LECTURA_PARCIAL: 'Lectura parcial',
  PLACA_ILEGIBLE: 'Placa localizada ilegible',
  AMBIGUEDAD_MULTIPLES_PLACAS: 'Ambigüedad · múltiples placas',
  SIN_PLACA: 'Sin placa localizada',
  SIN_PLACA_NOCTURNA: 'Sin placa · escena nocturna',
  SIN_PLACA_BAJA_LUZ: 'Sin placa · baja iluminación',
  SIN_PLACA_CONTRALUZ: 'Sin placa · contraluz',
  SIN_PLACA_DESENFOQUE: 'Sin placa · desenfoque alto',
  ARCHIVO_CORRUPTO: 'Archivo ilegible',
};

const LUZ_UI: Record<string, string> = {
  DIURNA: 'Diurna',
  BAJA_LUZ: 'Baja luz',
  NOCTURNA: 'Nocturna',
  CONTRALUZ: 'Contraluz',
  SOBREEXPUESTA: 'Sobreexpuesta',
};

function leerComoDataUrl(archivo: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const lector = new FileReader();
    lector.onload = () => resolve(String(lector.result ?? ''));
    lector.onerror = () => reject(new Error('No se pudo leer el archivo seleccionado'));
    lector.readAsDataURL(archivo);
  });
}

async function prepararImagenBase64(archivo: File): Promise<string> {
  const original = await leerComoDataUrl(archivo);
  if (archivo.size <= LIMITE_DIRECTO_BYTES) return original;

  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => {
      const escala = Math.min(1, LADO_MAX_PX / Math.max(img.naturalWidth, img.naturalHeight, 1));
      const ancho = Math.max(1, Math.round(img.naturalWidth * escala));
      const alto = Math.max(1, Math.round(img.naturalHeight * escala));
      const lienzo = document.createElement('canvas');
      lienzo.width = ancho;
      lienzo.height = alto;
      const ctx = lienzo.getContext('2d');
      if (!ctx) {
        resolve(original);
        return;
      }
      ctx.drawImage(img, 0, 0, ancho, alto);
      resolve(lienzo.toDataURL('image/jpeg', 0.88));
    };
    img.onerror = () => reject(new Error('El archivo no es una imagen válida'));
    img.src = original;
  });
}

const reducirMovimiento = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

/** Cuenta de 0 al valor (≈0,65 s, desacelerando). El componente se monta de nuevo con cada resultado (key). */
function useConteo(objetivo: number | null, ms = 650) {
  const [progreso, setProgreso] = useState(0);
  const animar = objetivo != null && !reducirMovimiento();
  useEffect(() => {
    if (!animar) return;
    let cuadro = 0;
    const inicio = performance.now();
    const paso = (t: number) => {
      const p = Math.min(1, (t - inicio) / ms);
      setProgreso(1 - (1 - p) ** 3);
      if (p < 1) cuadro = requestAnimationFrame(paso);
    };
    cuadro = requestAnimationFrame(paso);
    return () => cancelAnimationFrame(cuadro);
  }, [animar, ms]);
  if (objetivo == null) return 0;
  return animar ? objetivo * progreso : objetivo;
}

/** Placa revelada carácter a carácter, como la va leyendo el OCR (se monta de nuevo con cada resultado). */
function PlacaEscrita({ placa }: { placa: string | null }) {
  const [n, setN] = useState(0);
  const animar = !!placa && !reducirMovimiento();
  useEffect(() => {
    if (!animar || !placa) return;
    const id = window.setInterval(() => {
      setN((k) => {
        if (k + 1 >= placa.length) window.clearInterval(id);
        return Math.min(placa.length, k + 1);
      });
    }, 70);
    return () => window.clearInterval(id);
  }, [animar, placa]);
  if (!placa) return <PlateTag plate="???-???" big />;
  const visibles = animar ? n : placa.length;
  return <PlateTag plate={placa.slice(0, visibles) + placa.slice(visibles).replace(/[A-Z0-9]/g, '·')} big />;
}

const nivel = (v: number) => (v >= 0.75 ? 'alta' : v >= 0.45 ? 'media' : 'baja');

function Medidor({ etiqueta, valor, vacio = '—', orden }: { etiqueta: string; valor: number | null; vacio?: string; orden: number }) {
  const animado = useConteo(valor);
  return (
    <div className="vis-medidor vis-revela" style={{ '--i': orden } as React.CSSProperties}>
      <small>{etiqueta}</small>
      <b>{valor == null ? vacio : `${(animado * 100).toFixed(1)}%`}</b>
      <div className="vis-barra" aria-hidden>
        {valor != null && <span className={nivel(valor)} style={{ width: `${Math.max(2, valor * 100)}%` }} />}
      </div>
    </div>
  );
}

/** Traza deliberativa explicable del Agente de Visión (reutilizada en Detección y en Expediente). */
export function TrazaAgente({
  diagnostico,
  escena,
  pasos,
  compacto = false,
}: {
  diagnostico?: string | null;
  escena?: EscenaVision | null;
  pasos?: PasoAgente[] | null;
  compacto?: boolean;
}) {
  const lista = pasos ?? [];
  if (!diagnostico && lista.length === 0) return null;
  const luz = escena?.condicion_luz ? (LUZ_UI[escena.condicion_luz] ?? escena.condicion_luz) : null;

  return (
    <div className={`vis-traza ${compacto ? 'compacto' : ''}`}>
      <div className="vis-traza-cab">
        <small className="muted">PROCESO DELIBERATIVO DEL AGENTE</small>
        {diagnostico && (
          <span className={`tag-pill ${escena?.ambiguo ? 'vis-tag-alerta' : ''}`}>
            {DIAGNOSTICO_UI[diagnostico] ?? diagnostico}
          </span>
        )}
      </div>

      {escena && (luz || escena.luminancia != null || escena.nitidez != null) && (
        <div className="vis-escena-chips">
          {luz && <span>Escena: <b>{luz}</b></span>}
          {escena.luminancia != null && <span>Luminancia: <b>{escena.luminancia}</b></span>}
          {escena.nitidez != null && <span>Nitidez: <b>{escena.nitidez}</b></span>}
          {escena.fiabilidad_empirica != null && (
            <span>Fiabilidad memoria: <b>{(escena.fiabilidad_empirica * 100).toFixed(1)}%</b></span>
          )}
          {escena.fotograma_seleccionado && (
            <span>
              Fotograma: <b>{escena.fotograma_seleccionado}</b>
              {escena.fotogramas_totales ? ` (${escena.fotogramas_evaluados ?? 1}/${escena.fotogramas_totales})` : ''}
            </span>
          )}
        </div>
      )}

      {lista.length > 0 && (
        <ol className="vis-pasos-lista">
          {lista.map((p) => (
            <li key={p.paso} className="vis-paso-item">
              <span className="vis-paso-num">{p.paso}</span>
              <div className="vis-paso-cuerpo">
                <div className="vis-paso-top">
                  <code>{p.herramienta}</code>
                  <small>{p.ms.toFixed(0)} ms</small>
                </div>
                <small className="vis-paso-obs">{p.observacion}</small>
                <span className="vis-paso-res">{p.resultado}</span>
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export function PanelVision({ toast }: { toast: (t: string) => void }) {
  const [estado, setEstado] = useState<EstadoVision | null>(null);
  const [vistaPrevia, setVistaPrevia] = useState<string | null>(null);
  const [nombreArchivo, setNombreArchivo] = useState<string>('');
  const [resultado, setResultado] = useState<DeteccionPlaca | null>(null);
  const [analizando, setAnalizando] = useState(false);
  const [arrastrando, setArrastrando] = useState(false);
  const [intento, setIntento] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const consultarEstado = useCallback(async (sondeo = false) => {
    try {
      const e = await api.visionEstado(sondeo);
      setEstado(e);
    } catch {
      // Si la sesión expiró lo maneja api.ts; otros fallos transitorios no interrumpen la pantalla
    }
  }, []);

  useInterval(() => { void consultarEstado(true); }, 6000, true, true);

  const procesarArchivo = async (archivo: File | undefined) => {
    if (!archivo) return;
    if (!archivo.type.startsWith('image/')) {
      toast('Seleccione una imagen en formato JPG, PNG o WebP');
      return;
    }
    setAnalizando(true);
    setResultado(null);
    setNombreArchivo(archivo.name);
    try {
      const dataUrl = await prepararImagenBase64(archivo);
      setVistaPrevia(dataUrl);
      const r = await api.detectarPlaca(dataUrl);
      setResultado(r);
      setIntento((k) => k + 1);
      if (!r.detectada || r.ambiguo) {
        toast(r.error ?? 'No se detectó ninguna placa en la imagen');
      }
    } catch (err) {
      toast((err as Error).message);
    } finally {
      setAnalizando(false);
    }
  };

  const limpiar = () => {
    setVistaPrevia(null);
    setResultado(null);
    setNombreArchivo('');
    if (inputRef.current) inputRef.current.value = '';
  };

  const activo = estado?.disponible === true;
  const caja = resultado?.caja;
  const mem = estado?.memoria;
  const textoMemoria = mem && mem.revisados > 0 && mem.precision_empirica != null
    ? `${(mem.precision_empirica * 100).toFixed(1)}% (${mem.revisados} rev.)`
    : 'Calibración base';

  return (
    <Glass className="vis-panel">
      <div className="card-top-row">
        <div>
          <h2>Inspección de Imagen</h2>
          <small className="muted">
            Evaluación deliberativa en memoria (diagnóstico de escena, selección de herramientas y autocrítica).
          </small>
        </div>
        <span className={`badge-pill ${activo ? 'valid' : 'discard'}`}>
          <span className="b-dot" />
          {estado == null ? 'Consultando…' : activo ? 'Agente activo' : 'Servicio desconectado'}
        </span>
      </div>

      <div className="vis-status-strip">
        <div className="vis-metric">
          <small>Agente / Modelo</small>
          <b>{estado?.modelo_version ?? 'argos-agente-v1'}</b>
        </div>
        <div className="vis-metric">
          <small>Escala / Motor</small>
          <b>{estado?.imgsz ? `${estado.imgsz}–1120 px · ${(estado.dispositivo ?? 'cpu').toUpperCase()}` : '—'}</b>
        </div>
        <div className="vis-metric">
          <small>Cola / Sesión</small>
          <b>{estado ? `${estado.cola_pendiente} en cola · ${estado.procesados} proc.` : '—'}</b>
        </div>
        <div className="vis-metric" title="Precisión empírica calculada frente a los dictámenes de revisores humanos">
          <small>Memoria validada</small>
          <b>{estado ? textoMemoria : '—'}</b>
        </div>
      </div>

      <div className="vis-grid">
        <div>
          <input
            ref={inputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp"
            className="vis-input-oculto"
            onChange={(e) => void procesarArchivo(e.target.files?.[0])}
          />

          {!vistaPrevia ? (
            <div
              className={`vis-dropzone ${arrastrando ? 'activa' : ''}`}
              onDragOver={(e) => { e.preventDefault(); setArrastrando(true); }}
              onDragLeave={() => setArrastrando(false)}
              onDrop={(e) => {
                e.preventDefault();
                setArrastrando(false);
                void procesarArchivo(e.dataTransfer.files?.[0]);
              }}
            >
              <Icon name="camera" />
              <p>Arrastre una imagen o selecciónela desde su equipo</p>
              <small>Formatos admitidos: JPG, PNG, WebP</small>
              <button
                type="button"
                className="primary-glass-btn"
                disabled={analizando}
                onClick={() => inputRef.current?.click()}
              >
                {analizando ? 'Procesando…' : 'Seleccionar imagen'}
              </button>
            </div>
          ) : (
            <div>
              <div className="vis-preview-wrap">
                <div className="vis-stage">
                  <img src={vistaPrevia} alt={`Vista previa ${nombreArchivo}`} />
                  {analizando && (
                    <div className="vis-escaneo" aria-hidden>
                      <span className="vis-escaneo-linea" />
                    </div>
                  )}
                  {analizando && <div className="vis-escaneo-estado" role="status"><span className="vis-giro" /> Evaluando escena y herramientas…</div>}
                  {caja && caja.ancho_img > 0 && caja.alto_img > 0 && (
                    <div
                      key={intento}
                      className="vis-bbox"
                      style={{
                        left: `${(caja.x1 / caja.ancho_img) * 100}%`,
                        top: `${(caja.y1 / caja.alto_img) * 100}%`,
                        width: `${((caja.x2 - caja.x1) / caja.ancho_img) * 100}%`,
                        height: `${((caja.y2 - caja.y1) / caja.alto_img) * 100}%`,
                      }}
                    >
                      <span className="vis-bbox-tag">
                        {resultado?.placa_candidata ?? 'Placa'} · {((resultado?.confianza_deteccion ?? 0) * 100).toFixed(1)}%
                      </span>
                    </div>
                  )}
                </div>
              </div>
              <div className="vis-actions">
                <button
                  type="button"
                  className="primary-glass-btn"
                  disabled={analizando}
                  onClick={() => inputRef.current?.click()}
                >
                  {analizando ? 'Analizando…' : 'Analizar otra imagen'}
                </button>
                <button type="button" className="glass-btn" disabled={analizando} onClick={limpiar}>
                  Limpiar
                </button>
              </div>
            </div>
          )}
        </div>

        <div className="vis-result-box">
          <div className="card-top-row">
            <small className="muted">RESULTADO DEL AGENTE</small>
            {resultado && <span className="tag-pill">{resultado.tiempo_ms.toFixed(0)} ms</span>}
          </div>

          {analizando ? (
            <div className="vis-esqueleto" aria-label="Analizando imagen">
              <span style={{ width: '62%', height: 54 }} />
              <span style={{ width: '45%' }} />
              <span style={{ width: '90%' }} />
              <span style={{ width: '75%' }} />
            </div>
          ) : !resultado ? (
            <div className="empty-cell">
              Seleccione una imagen para ejecutar el diagnóstico de escena y el reconocimiento.
            </div>
          ) : !resultado.detectada ? (
            <div key={intento}>
              <div className="glass-notice vis-revela">
                <b>Sin detección:</b> {resultado.error ?? 'No se encontró ninguna placa con el umbral configurado.'}
              </div>
              <TrazaAgente diagnostico={resultado.diagnostico} escena={resultado.escena} pasos={resultado.pasos} />
            </div>
          ) : (
            <div key={intento}>
              {resultado.ambiguo && (
                <div className="glass-notice vis-revela" style={{ marginBottom: 12 }}>
                  <b>Alerta de autocrítica:</b> {resultado.error ?? 'Múltiples placas detectadas en la misma escena.'}
                </div>
              )}

              <div className="vis-revela" style={{ margin: '12px 0', '--i': 0 } as React.CSSProperties}>
                <PlacaEscrita placa={resultado.placa_candidata} />
              </div>

              {resultado.recorte_base64 && (
                <div className="vis-revela" style={{ marginBottom: 14, '--i': 1 } as React.CSSProperties}>
                  <small className="muted">RECORTE DE PLACA</small>
                  <img src={resultado.recorte_base64} alt="Recorte de placa detectada" className="vis-crop-img" />
                </div>
              )}

              <div className="statlist">
                <Medidor orden={2} etiqueta="Detección de placa" valor={resultado.confianza_deteccion} />
                <Medidor orden={3} etiqueta="Lectura OCR" valor={resultado.confianza_ocr} vacio="Ilegible" />
                <Medidor orden={4} etiqueta="Confianza calibrada" valor={resultado.confianza} />
                <div className="vis-revela" style={{ '--i': 5 } as React.CSSProperties}>
                  <small>Texto leído</small>
                  <b>{resultado.texto_ocr ?? '—'}</b>
                </div>
              </div>

              <TrazaAgente diagnostico={resultado.diagnostico} escena={resultado.escena} pasos={resultado.pasos} />
            </div>
          )}

          <p className="vis-privacy-note">
            Procesamiento en memoria sin almacenamiento en disco · Ley N.° 29733.
          </p>
        </div>
      </div>
    </Glass>
  );
}
