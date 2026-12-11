#!/usr/bin/env python3
"""Servicio de captura de cámara ARGOS (host, lector único V4L2).

Responsabilidades:
  1. Único proceso que abre la cámara virtual V4L2 (`CelularARGOS`, expuesta por scrcpy + v4l2loopback)
     usando `cv2.VideoCapture(N, cv2.CAP_V4L2)`. Nunca hardcodea `/dev/video2` ni abre la webcam
     integrada (`/dev/video0`, `/dev/video1`).
  2. Mantiene un búfer circular en RAM de cuadros 1080p (~3 s) con marca de tiempo monotónica
     (`time.monotonic()`) y UTC para extraer evidencia sin comprimir en reposo.
  3. Cuando el panel web tiene espectadores activos (máx. configurado en backend), redimensiona a
     640×360 y codifica un único flujo JPEG (~10–15 fps) hacia `POST /api/camara/ingesta` en
     `127.0.0.1:8000` autenticado con `X-Api-Key`. Sin espectadores, no consume CPU de codificación.
  4. Resiliente ante caídas de scrcpy o ausencia de señal: reporta `sin_senal` y reintenta abrir
     re-resolviendo `/sys/class/video4linux/*/name`, sin detener nunca procesos del ESP32.
  5. Expone control local exclusivamente en `127.0.0.1` (`GET /salud`, y punto de extensión para
     capturar cuadros alrededor de un instante `T`).

Uso:
  python3 agente/camara.py
  python3 agente/camara.py --etiqueta CelularARGOS --preview-fps 12
"""
from __future__ import annotations

import argparse
import collections
import http.client
import json
import logging
import os
import re
import signal
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
import cv2
import numpy as np

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [camara] %(message)s")
log = logging.getLogger("argos.camara")

RAIZ_REPO = Path(__file__).resolve().parent.parent
ENV_ARCHIVO = RAIZ_REPO / ".env"
SYS_V4L2 = Path("/sys/class/video4linux")
INDICES_BLOQUEADOS = {0, 1}  # Webcam integrada de la laptop: nunca usar
TIMEOUT_SIN_CUADRO_S = 3.0
TIMEOUT_CONGELADO_S = 3.5


def _leer_env(nombre: str, defecto: str = "") -> str:
    valor = os.environ.get(nombre)
    if valor is not None and valor.strip() != "":
        return valor.strip()
    if ENV_ARCHIVO.is_file():
        for linea in ENV_ARCHIVO.read_text(encoding="utf-8", errors="ignore").splitlines():
            texto = linea.strip()
            if not texto or texto.startswith("#") or "=" not in texto:
                continue
            clave, _, val = texto.partition("=")
            if clave.strip() == nombre:
                limpio = val.strip().strip('"').strip("'")
                if limpio != "":
                    return limpio
    return defecto


def _leer_clave_api() -> str:
    clave = _leer_env("ARGOS_CLAVE_CAMARA") or _leer_env("ARGOS_CLAVE_AGENTE")
    if not clave:
        raise SystemExit(
            "✗ Falta ARGOS_CLAVE_AGENTE (o ARGOS_CLAVE_CAMARA) en .env o entorno.\n"
            "  Créala con: docker compose exec backend python -m app.claves crear agente OPERADOR"
        )
    return clave


def resolver_dispositivo_v4l2(
    etiqueta: str,
    dispositivo_explicito: str = "",
) -> tuple[int, str] | None:
    """Resuelve `(indice, '/dev/videoN')` buscando `etiqueta` en `/sys/class/video4linux/*/name`.

    Nunca devuelve los índices 0 o 1 (reservados para la webcam integrada de la laptop).
    """
    if dispositivo_explicito.strip():
        bruto = dispositivo_explicito.strip()
        m = re.fullmatch(r"(?:/dev/video)?(\d+)", bruto)
        if not m:
            raise ValueError(f"Dispositivo V4L2 inválido: {bruto!r}")
        idx = int(m.group(1))
        if idx in INDICES_BLOQUEADOS:
            raise ValueError(
                f"El dispositivo /dev/video{idx} corresponde a la webcam integrada y está bloqueado."
            )
        ruta = Path(f"/dev/video{idx}")
        return (idx, str(ruta)) if ruta.exists() else None

    if not SYS_V4L2.is_dir():
        return None

    objetivo = etiqueta.strip().lower()
    candidatos: list[tuple[int, str, str]] = []
    for entrada in SYS_V4L2.iterdir():
        m = re.fullmatch(r"video(\d+)", entrada.name)
        if not m:
            continue
        idx = int(m.group(1))
        if idx in INDICES_BLOQUEADOS:
            continue
        archivo_nombre = entrada / "name"
        if not archivo_nombre.is_file():
            continue
        try:
            nombre = archivo_nombre.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        candidatos.append((idx, f"/dev/video{idx}", nombre))

    candidatos.sort(key=lambda item: item[0])
    for idx, ruta, nombre in candidatos:
        if nombre.lower() == objetivo and Path(ruta).exists():
            return (idx, ruta)
    return None


@dataclass(frozen=True)
class ConfigCamara:
    etiqueta: str = "CelularARGOS"
    dispositivo: str = ""
    ancho: int = 1920
    alto: int = 1080
    fps: float = 30.0
    preview_ancho: int = 640
    preview_alto: int = 360
    preview_fps: float = 12.0
    preview_calidad: int = 75
    buffer_segundos: float = 3.0
    desfase_ms: float = 0.0
    api_url: str = "http://127.0.0.1:8000"
    control_host: str = "127.0.0.1"
    control_puerto: int = 8090
    clave_api: str = ""


@dataclass(frozen=True)
class CuadroCapturado:
    secuencia: int
    t_monotonic: float
    capturada_en: datetime
    frame_bgr: np.ndarray


def _escalar_preview(frame_bgr: np.ndarray, max_ancho: int, max_alto: int) -> np.ndarray:
    """Reduce el cuadro 1080p al tamaño de vista previa preservando relación de aspecto."""
    alto, ancho = frame_bgr.shape[:2]
    if ancho <= max_ancho and alto <= max_alto:
        return frame_bgr
    escala = min(max_ancho / float(ancho), max_alto / float(alto))
    nuevo_ancho = max(2, int(round(ancho * escala)))
    nuevo_alto = max(2, int(round(alto * escala)))
    return cv2.resize(frame_bgr, (nuevo_ancho, nuevo_alto), interpolation=cv2.INTER_AREA)


class ServicioCamara:
    """Único lector de V4L2 con búfer circular 1080p y transmisión 640×360 bajo demanda."""

    def __init__(self, cfg: ConfigCamara) -> None:
        self.cfg = cfg
        capacidad = max(15, int(round(cfg.buffer_segundos * max(cfg.fps, 1.0))) + 10)
        self._buffer: collections.deque[CuadroCapturado] = collections.deque(maxlen=capacidad)
        self._tiempos_captura: collections.deque[float] = collections.deque(maxlen=40)
        self._tiempos_preview: collections.deque[float] = collections.deque(maxlen=25)

        self._lock = threading.Lock()
        self._cond_cuadro = threading.Condition(self._lock)
        self._detener = threading.Event()
        self._debe_transmitir = threading.Event()

        self._secuencia = 0
        self._estado = "iniciando"  # iniciando | conectada | sin_senal
        self._dispositivo_actual: str | None = None
        self._resolucion_captura: str | None = None
        self._resolucion_preview: str = f"{cfg.preview_ancho}x{cfg.preview_alto}"
        self._ultimo_cuadro_mono: float = 0.0
        self._ultimo_cuadro_utc: str | None = None
        self._ultimo_error: str | None = "Iniciando captura de cámara…"
        self._transmitiendo = False
        self._espectadores = 0
        self._max_espectadores = 2

        self._hilos: list[threading.Thread] = []

    # ------------------------------------------------------------------ ciclo de vida

    def iniciar(self) -> None:
        objetivos = [
            ("captura-v4l2", self._bucle_captura),
            ("estado-backend", self._bucle_estado),
            ("ingesta-preview", self._bucle_ingesta),
        ]
        for nombre, fn in objetivos:
            hilo = threading.Thread(target=fn, name=nombre, daemon=True)
            hilo.start()
            self._hilos.append(hilo)

    def detener(self) -> None:
        self._detener.set()
        self._debe_transmitir.set()
        with self._cond_cuadro:
            self._cond_cuadro.notify_all()
        for hilo in self._hilos:
            hilo.join(timeout=2.5)

    # ------------------------------------------------------------------ estado / métricas

    @staticmethod
    def _calcular_fps(marcas: collections.deque[float], ahora: float) -> float:
        if len(marcas) < 2:
            return 0.0
        if ahora - marcas[-1] > 1.5:
            return 0.0
        span = marcas[-1] - marcas[0]
        if span <= 0.0:
            return 0.0
        return round((len(marcas) - 1) / span, 1)

    def instantanea_estado(self) -> dict:
        ahora = time.monotonic()
        with self._lock:
            estado = self._estado
            error = self._ultimo_error
            # Si cap.read() quedó bloqueado en el driver V4L2 más de TIMEOUT_SIN_CUADRO_S, reflejarlo ya
            if estado == "conectada" and self._ultimo_cuadro_mono > 0:
                if ahora - self._ultimo_cuadro_mono > TIMEOUT_SIN_CUADRO_S:
                    estado = "sin_senal"
                    error = "Sin cuadros nuevos desde la cámara"

            buf_n = len(self._buffer)
            buf_s = (
                round(self._buffer[-1].t_monotonic - self._buffer[0].t_monotonic, 2)
                if buf_n >= 2
                else 0.0
            )
            fps_cap = self._calcular_fps(self._tiempos_captura, ahora)
            fps_prev = self._calcular_fps(self._tiempos_preview, ahora) if self._transmitiendo else 0.0

            return {
                "estado": estado,
                "etiqueta": self.cfg.etiqueta,
                "dispositivo": self._dispositivo_actual,
                "resolucion_captura": self._resolucion_captura,
                "fps_captura": fps_cap,
                "resolucion_preview": self._resolucion_preview,
                "fps_preview": fps_prev,
                "buffer_cuadros": buf_n,
                "buffer_segundos": buf_s,
                "desfase_camara_ms": self.cfg.desfase_ms,
                "transmitiendo": self._transmitiendo,
                "ultimo_cuadro_en": self._ultimo_cuadro_utc,
                "error": error,
            }

    def salud_local(self) -> dict:
        datos = self.instantanea_estado()
        with self._lock:
            datos["espectadores"] = self._espectadores
            datos["max_espectadores"] = self._max_espectadores
        datos["t_monotonic"] = round(time.monotonic(), 6)
        return datos

    def _marcar_sin_senal(self, mensaje: str, dispositivo: str | None = None) -> None:
        with self._cond_cuadro:
            cambio = self._estado != "sin_senal" or self._ultimo_error != mensaje
            self._estado = "sin_senal"
            if dispositivo is not None:
                self._dispositivo_actual = dispositivo
            self._ultimo_error = mensaje
            self._tiempos_captura.clear()
            self._cond_cuadro.notify_all()
        if cambio:
            log.warning("Sin señal de cámara: %s", mensaje)

    # ------------------------------------------------------------------ hilo 1: lector único V4L2

    def _bucle_captura(self) -> None:
        log.info(
            "Iniciando lector V4L2 (etiqueta=%r, objetivo=%dx%d@%.0ffps, búfer=%.1fs)",
            self.cfg.etiqueta, self.cfg.ancho, self.cfg.alto, self.cfg.fps, self.cfg.buffer_segundos,
        )
        while not self._detener.is_set():
            try:
                resuelto = resolver_dispositivo_v4l2(self.cfg.etiqueta, self.cfg.dispositivo)
            except ValueError as exc:
                self._marcar_sin_senal(str(exc), dispositivo=None)
                self._detener.wait(3.0)
                continue

            if resuelto is None:
                self._marcar_sin_senal(
                    f"Dispositivo '{self.cfg.etiqueta}' no encontrado. Ejecute ./scripts/camara.sh",
                    dispositivo=None,
                )
                self._detener.wait(2.0)
                continue

            indice, ruta_dev = resuelto
            cap = cv2.VideoCapture(indice, cv2.CAP_V4L2)
            if not cap.isOpened():
                cap.release()
                self._marcar_sin_senal(
                    f"Esperando señal en {ruta_dev} (inicie scrcpy o revise si otro proceso lo abrió)",
                    dispositivo=ruta_dev,
                )
                self._detener.wait(1.5)
                continue

            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(self.cfg.ancho))
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(self.cfg.alto))
            cap.set(cv2.CAP_PROP_FPS, float(self.cfg.fps))

            log.info("Dispositivo %s (%s) abierto con CAP_V4L2", ruta_dev, self.cfg.etiqueta)
            muestra_anterior: np.ndarray | None = None
            inicio_congelado: float | None = None

            try:
                while not self._detener.is_set():
                    ok, frame = cap.read()
                    ahora_mono = time.monotonic()
                    if not ok or frame is None or frame.size == 0:
                        self._marcar_sin_senal(
                            f"Se perdió la señal de video en {ruta_dev}. Reintentando…",
                            dispositivo=ruta_dev,
                        )
                        break

                    # Detección ligera de búfer congelado en v4l2loopback tras caída abrupta de scrcpy
                    muestra = frame[::48, ::48]
                    if muestra_anterior is not None and muestra.shape == muestra_anterior.shape and np.array_equal(muestra, muestra_anterior):
                        if inicio_congelado is None:
                            inicio_congelado = ahora_mono
                        elif ahora_mono - inicio_congelado >= TIMEOUT_CONGELADO_S:
                            self._marcar_sin_senal(
                                f"Flujo detenido en {ruta_dev} (sin cambios en {TIMEOUT_CONGELADO_S:.1f} s). Reabriendo…",
                                dispositivo=ruta_dev,
                            )
                            break
                    else:
                        muestra_anterior = muestra.copy()
                        inicio_congelado = None

                    capturada_utc = datetime.now(timezone.utc)
                    alto, ancho = frame.shape[:2]
                    res_texto = f"{ancho}x{alto}"

                    with self._cond_cuadro:
                        era_conectada = self._estado == "conectada"
                        self._secuencia += 1
                        cuadro = CuadroCapturado(
                            secuencia=self._secuencia,
                            t_monotonic=ahora_mono,
                            capturada_en=capturada_utc,
                            frame_bgr=frame,
                        )
                        self._buffer.append(cuadro)
                        self._tiempos_captura.append(ahora_mono)
                        self._estado = "conectada"
                        self._dispositivo_actual = ruta_dev
                        self._resolucion_captura = res_texto
                        self._ultimo_cuadro_mono = ahora_mono
                        self._ultimo_cuadro_utc = capturada_utc.isoformat()
                        self._ultimo_error = None
                        self._cond_cuadro.notify_all()

                    if not era_conectada:
                        log.info("Señal activa en %s (%s)", ruta_dev, res_texto)
            finally:
                cap.release()

            if not self._detener.is_set():
                self._detener.wait(1.5)

    # ------------------------------------------------------------------ hilo 2: telemetría y control

    def _bucle_estado(self) -> None:
        url = self.cfg.api_url.rstrip("/") + "/api/camara/estado?esperar=2.0"
        aviso_red = False
        while not self._detener.is_set():
            cuerpo = json.dumps(self.instantanea_estado()).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=cuerpo,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Api-Key": self.cfg.clave_api,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=6) as resp:
                    datos = json.loads(resp.read().decode("utf-8"))
                aviso_red = False
                espectadores = int(datos.get("espectadores") or 0)
                max_esp = int(datos.get("max_espectadores") or 2)
                transmitir = bool(datos.get("transmitir"))
                with self._lock:
                    self._espectadores = espectadores
                    self._max_espectadores = max_esp
                if transmitir:
                    self._debe_transmitir.set()
                else:
                    self._debe_transmitir.clear()
            except urllib.error.HTTPError as exc:
                self._debe_transmitir.clear()
                detalle = exc.read().decode("utf-8", errors="ignore")
                log.error("Backend rechazó reporte de cámara (%s): %s", exc.code, detalle)
                self._detener.wait(3.0)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                self._debe_transmitir.clear()
                if not aviso_red:
                    log.warning("Backend no disponible en %s (%s). Reintentando…", self.cfg.api_url, exc)
                    aviso_red = True
                self._detener.wait(2.0)

    # ------------------------------------------------------------------ hilo 3: ingesta preview 640×360

    def _esperar_siguiente_cuadro(self, seq_anterior: int, timeout: float = 0.5) -> CuadroCapturado | None:
        limite = time.monotonic() + timeout
        with self._cond_cuadro:
            while not self._detener.is_set() and self._debe_transmitir.is_set():
                if self._estado != "conectada":
                    return None
                if self._buffer and self._buffer[-1].secuencia > seq_anterior:
                    return self._buffer[-1]
                restante = limite - time.monotonic()
                if restante <= 0:
                    return None
                self._cond_cuadro.wait(timeout=restante)
        return None

    def _bucle_ingesta(self) -> None:
        parsed = urllib.parse.urlparse(self.cfg.api_url)
        host = parsed.hostname or "127.0.0.1"
        puerto = parsed.port or (443 if parsed.scheme == "https" else 80)
        ruta = parsed.path.rstrip("/") + "/api/camara/ingesta"
        intervalo_objetivo = 1.0 / max(1.0, min(self.cfg.preview_fps, 20.0))
        calidad = max(40, min(90, int(self.cfg.preview_calidad)))

        while not self._detener.is_set():
            if not self._debe_transmitir.wait(timeout=0.5):
                continue
            if self._detener.is_set():
                break
            if self.instantanea_estado()["estado"] != "conectada":
                self._detener.wait(0.3)
                continue

            conn: http.client.HTTPConnection | None = None
            try:
                conn = (
                    http.client.HTTPSConnection(host, puerto, timeout=10)
                    if parsed.scheme == "https"
                    else http.client.HTTPConnection(host, puerto, timeout=10)
                )
                conn.putrequest("POST", ruta)
                conn.putheader("X-Api-Key", self.cfg.clave_api)
                conn.putheader("Content-Type", "application/octet-stream")
                conn.putheader("Transfer-Encoding", "chunked")
                conn.putheader("Connection", "close")
                conn.endheaders()
                if conn.sock is not None:
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

                with self._lock:
                    self._transmitiendo = True
                    self._tiempos_preview.clear()
                log.info(
                    "Iniciando transmisión de vista previa (%dx%d @ %.0f fps)",
                    self.cfg.preview_ancho, self.cfg.preview_alto, self.cfg.preview_fps,
                )

                ultima_seq = 0
                proximo_envio = 0.0
                while not self._detener.is_set() and self._debe_transmitir.is_set():
                    cuadro = self._esperar_siguiente_cuadro(ultima_seq, timeout=0.5)
                    if cuadro is None:
                        if self.instantanea_estado()["estado"] != "conectada":
                            break
                        continue

                    ahora = time.monotonic()
                    if ahora < proximo_envio:
                        espera = proximo_envio - ahora
                        if espera > 0.002:
                            self._detener.wait(min(espera, 0.05))
                        continue

                    ultima_seq = cuadro.secuencia
                    proximo_envio = ahora + intervalo_objetivo

                    reducido = _escalar_preview(cuadro.frame_bgr, self.cfg.preview_ancho, self.cfg.preview_alto)
                    ok_jpg, buf_jpg = cv2.imencode(
                        ".jpg", reducido, [int(cv2.IMWRITE_JPEG_QUALITY), calidad]
                    )
                    if not ok_jpg:
                        continue
                    jpg_bytes = buf_jpg.tobytes()
                    payload = struct.pack(">I", len(jpg_bytes)) + jpg_bytes
                    chunk = f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n"
                    conn.send(chunk)

                    h_p, w_p = reducido.shape[:2]
                    with self._lock:
                        self._resolucion_preview = f"{w_p}x{h_p}"
                        self._tiempos_preview.append(time.monotonic())

                # Cierre limpio de la transmisión chunked
                try:
                    conn.send(b"0\r\n\r\n")
                    resp = conn.getresponse()
                    resp.read()
                except Exception:
                    pass
                log.info("Transmisión de vista previa detenida (sin espectadores o sin señal)")
            except (OSError, http.client.HTTPException) as exc:
                log.warning("Conexión de ingesta cerrada (%s). Reintentando si hay espectadores…", exc)
                self._detener.wait(0.8)
            finally:
                with self._lock:
                    self._transmitiendo = False
                    self._tiempos_preview.clear()
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass


def _crear_manejador_control(servicio: ServicioCamara):
    class ManejadorControl(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _responder(self, codigo: int, cuerpo: dict) -> None:
            datos = json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/") in ("", "/salud"):
                self._responder(200, servicio.salud_local())
                return
            self._responder(404, {"detail": "Ruta no encontrada"})

    return ManejadorControl


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default=_leer_env("API_URL", "http://127.0.0.1:8000"))
    p.add_argument("--etiqueta", default=_leer_env("CAMARA_ETIQUETA", "CelularARGOS"))
    p.add_argument("--dispositivo", default=_leer_env("CAMARA_DISPOSITIVO", ""))
    p.add_argument("--ancho", type=int, default=int(_leer_env("CAMARA_ANCHO", "1920")))
    p.add_argument("--alto", type=int, default=int(_leer_env("CAMARA_ALTO", "1080")))
    p.add_argument("--fps", type=float, default=float(_leer_env("CAMARA_FPS", "30")))
    p.add_argument("--preview-ancho", type=int, default=int(_leer_env("CAMARA_PREVIEW_ANCHO", "640")))
    p.add_argument("--preview-alto", type=int, default=int(_leer_env("CAMARA_PREVIEW_ALTO", "360")))
    p.add_argument("--preview-fps", type=float, default=float(_leer_env("CAMARA_PREVIEW_FPS", "12")))
    p.add_argument("--preview-calidad", type=int, default=int(_leer_env("CAMARA_PREVIEW_CALIDAD", "75")))
    p.add_argument("--buffer-segundos", type=float, default=float(_leer_env("CAMARA_BUFFER_SEGUNDOS", "3.0")))
    p.add_argument("--desfase-ms", type=float, default=float(_leer_env("CAMARA_DESFASE_MS", "0")))
    p.add_argument("--control-puerto", type=int, default=int(_leer_env("CAMARA_CONTROL_PUERTO", "8090")))
    args = p.parse_args()

    cfg = ConfigCamara(
        etiqueta=args.etiqueta,
        dispositivo=args.dispositivo,
        ancho=args.ancho,
        alto=args.alto,
        fps=args.fps,
        preview_ancho=args.preview_ancho,
        preview_alto=args.preview_alto,
        preview_fps=args.preview_fps,
        preview_calidad=args.preview_calidad,
        buffer_segundos=args.buffer_segundos,
        desfase_ms=args.desfase_ms,
        api_url=args.api,
        control_host="127.0.0.1",  # siempre local en la laptop
        control_puerto=args.control_puerto,
        clave_api=_leer_clave_api(),
    )

    servicio = ServicioCamara(cfg)
    servicio.iniciar()

    servidor = ThreadingHTTPServer((cfg.control_host, cfg.control_puerto), _crear_manejador_control(servicio))
    log.info(
        "Control local de cámara en http://%s:%d/salud (backend=%s)",
        cfg.control_host, cfg.control_puerto, cfg.api_url,
    )

    def _salir(_sig, _frame) -> None:
        threading.Thread(target=servidor.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _salir)
    signal.signal(signal.SIGINT, _salir)

    try:
        servidor.serve_forever()
    finally:
        log.info("Deteniendo servicio de cámara…")
        servicio.detener()
        servidor.server_close()


if __name__ == "__main__":
    main()
