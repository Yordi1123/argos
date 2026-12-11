import { useState } from 'react';
import { api, hora, type EstadoCamara } from './api';
import { Icon } from './components';
import { useInterval } from './hooks';
import './monitor.css';

/** Cámara del punto de control: flujo MJPEG real (640×360) desde el servicio de captura V4L2. */
export function CamaraEnVivo({
  pausado,
  estado,
  cargando,
  onRefrescar,
}: {
  pausado: boolean;
  estado: EstadoCamara | null;
  cargando: boolean;
  onRefrescar: () => void;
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
        <div className="glass-tag mon-espectadores-tag">
          Espectadores {espectadoresTxt}
        </div>
      </div>
    </div>
  );
}
