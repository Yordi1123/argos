import { useState } from 'react';
import { api, hora, type EstadoCamara, type LecturaEsp32 } from './api';
import { Icon } from './components';
import { useInterval } from './hooks';
import './monitor.css';

/** Cámara del punto de control: flujo MJPEG real (640×360) desde el servicio de captura V4L2. */
export function CamaraEnVivo({
  pausado,
  estado,
  cargando,
  onRefrescar,
  ultimaLectura,
  esp32Conectado = false,
}: {
  pausado: boolean;
  estado: EstadoCamara | null;
  cargando: boolean;
  onRefrescar: () => void;
  ultimaLectura?: LecturaEsp32 | null;
  esp32Conectado?: boolean;
}) {
  const [ahora, setAhora] = useState(() => new Date());
  const [intento, setIntento] = useState(1);
  const [conectado, setConectado] = useState(false);
  const [errorStream, setErrorStream] = useState(false);

  const servicioActivo = estado?.servicio_conectado === true;
  const camaraLista = servicioActivo && estado?.estado === 'conectada';
  const limiteOcupado = camaraLista && errorStream && estado.espectadores >= estado.max_espectadores;
  const mostrarStream = !pausado && camaraLista && !errorStream;

  useInterval(() => setAhora(new Date()), 1000, !pausado && camaraLista);

  // Reconexión automática cuando la cámara vuelve a reportarse conectada y hay cupo libre
  useInterval(
    () => {
      setErrorStream(false);
      setConectado(false);
      setIntento((n) => n + 1);
    },
    2500,
    !pausado && camaraLista && errorStream && !limiteOcupado,
  );

  const reintentar = () => {
    setErrorStream(false);
    setConectado(false);
    setIntento((n) => n + 1);
    onRefrescar();
  };

  const etiqueta = estado?.etiqueta || 'CelularARGOS';
  const dispositivo = estado?.dispositivo ?? 'USB / V4L2';
  const espectadoresTxt = estado ? `${estado.espectadores}/${estado.max_espectadores}` : '—';

  let tituloEstado = 'Sin señal de cámara';
  let detalleEstado = estado?.error ?? 'Esperando señal de video desde scrcpy / V4L2.';
  if (cargando && !estado) {
    tituloEstado = 'Consultando servicio de captura…';
    detalleEstado = 'Verificando estado de la cámara en el servidor local.';
  } else if (pausado) {
    tituloEstado = 'Vista en vivo en pausa';
    detalleEstado = 'Flujo detenido para liberar cupo de espectador y CPU.';
  } else if (!servicioActivo) {
    tituloEstado = 'Servicio de captura desconectado';
    detalleEstado = estado?.error ?? 'Ejecute python3 agente/camara.py en la laptop de campo.';
  } else if (limiteOcupado) {
    tituloEstado = `Límite de espectadores alcanzado (${espectadoresTxt})`;
    detalleEstado = 'Cierre otra pestaña con monitoreo activo o pause su transmisión para conectar.';
  } else if (errorStream) {
    tituloEstado = 'Reconectando transmisión…';
    detalleEstado = 'Esperando el siguiente fotograma de vista previa desde el servidor.';
  }

  const puntoClase = pausado
    ? 'mon-detenido'
    : mostrarStream && conectado
      ? ''
      : 'mon-sin-senal';

  return (
    <div className="camera-view mon-camara">
      <div className="reticle top-left" />
      <div className="reticle top-right" />
      <div className="reticle bottom-left" />
      <div className="reticle bottom-right" />

      {mostrarStream ? (
        <>
          <img
            key={intento}
            className="mon-video"
            src={api.urlStreamCamara(intento)}
            alt={`Cámara en vivo ${etiqueta}`}
            onLoad={() => {
              setConectado(true);
              setErrorStream(false);
            }}
            onError={() => {
              setConectado(false);
              setErrorStream(true);
              onRefrescar();
            }}
          />
          {!conectado && (
            <div className="mon-overlay-espera" role="status">
              <span className="mon-spinner" aria-hidden />
              <span>Conectando flujo de cámara…</span>
            </div>
          )}
          <div className="scanline" />
        </>
      ) : (
        <div className="mon-sin-senal-box" role="status">
          <span className="mon-sin-senal-ico"><Icon name="camera" /></span>
          <strong>{tituloEstado}</strong>
          <p>{detalleEstado}</p>
          {!pausado && (limiteOcupado || errorStream || !camaraLista) && (
            <button type="button" className="glass-btn sm" onClick={reintentar}>
              Reintentar
            </button>
          )}
        </div>
      )}

      <div className="cam-top">
        <div className="hud-pill">
          <span className={`live-dot ${puntoClase}`} />
          <b>{etiqueta}</b> · {dispositivo}
        </div>
        <div className="glass-tag mon-reloj">
          {pausado
            ? 'EN PAUSA'
            : mostrarStream && conectado
              ? `● EN VIVO ${hora(ahora)}`
              : camaraLista && !errorStream
                ? 'CONECTANDO…'
                : 'SIN SEÑAL'}
        </div>
      </div>

      <div className="cam-bottom">
        <div className="glass-tag">
          {camaraLista
            ? `${estado.resolucion_preview ?? '640x360'} · ${estado.fps_preview.toFixed(1)} FPS (vista previa)`
            : 'Vista previa inactiva'}
        </div>
        <div className="mon-bottom-right">
          {esp32Conectado && ultimaLectura && ultimaLectura.estado === 'OK' && (
            <div
              key={ultimaLectura.id_esp32}
              className={`glass-tag mon-radar-tag ${ultimaLectura.exceso ? 'exceso' : ''}`}
            >
              RADAR {ultimaLectura.velocidad_kmh.toFixed(1)} km/h
            </div>
          )}
          <div className="glass-tag mon-espectadores-tag">
            Espectadores {espectadoresTxt}
          </div>
        </div>
      </div>
    </div>
  );
}

/** Últimas 16 lecturas reales del ESP32 como barras: rojas las que superan el límite. */
export function HistorialLecturas({ lecturas, limite }: { lecturas: LecturaEsp32[]; limite: number }) {
  const velocidades = lecturas.map((l) => l.velocidad_kmh);
  const max = Math.max(limite * 1.6, limite < 10 ? 5 : 10, ...velocidades);
  return (
    <div className="mon-historial" aria-label="Últimas lecturas reales del ESP32">
      {Array.from({ length: 16 }, (_, i) => lecturas[lecturas.length - 16 + i]).map((item, i) => {
        if (!item) {
          return <span key={i} className="vacia" style={{ height: '8%' }} />;
        }
        const cls = item.estado !== 'OK' ? 'anomala' : item.exceso ? 'exceso' : '';
        const h = Math.max(10, Math.min(100, (item.velocidad_kmh / max) * 100));
        const hTexto = hora(new Date(item.ocurrido_en));
        return (
          <span
            key={`${item.id_esp32}-${i}`}
            className={cls}
            style={{ height: `${h}%` }}
            title={`#${item.id_esp32} · ${item.velocidad_kmh.toFixed(1)} km/h · ${item.estado} · ${hTexto}`}
          />
        );
      })}
      <i style={{ bottom: `${Math.min(95, (limite / max) * 100)}%` }} />
    </div>
  );
}
