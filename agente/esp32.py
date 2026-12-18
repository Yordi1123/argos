#!/usr/bin/env python3
"""Servicio serial del microcontrolador ESP32 + barreras láser ARGOS (host).

Responsabilidades:
  1. Lee continuamente por USB serial (115200 baudios) las líneas del firmware ESP32 v0.2
     (`INFO,*`, `EV,*`, `DBG,*`, `FALLA,*`, y soporta automáticamente `CUT2,*` si se añade).
  2. Publica en tiempo real el estado de conexión/barreras (`POST /api/esp32/estado`) y cada
     lectura vehicular (`POST /api/esp32/lectura`) al backend con `X-Api-Key` (`OPERADOR`).
  3. Aplica D1 en origen: solo los excesos válidos (y opcionalmente `INCIERTO` según política)
     piden 5 fotogramas 1080p a `POST http://127.0.0.1:8090/capturar` (`agente/camara.py`),
     guardan el sidecar `.json` y registran el evento idempotente en `POST /api/eventos`.
  4. Totalmente independiente de la cámara (Regla 4): si la cámara falla o está sin señal,
     el servicio registra el aviso y sigue midiendo por serial sin detenerse.

Uso:
  python3 agente/esp32.py                         # auto-detecta puerto y usa la config del ESP32
  python3 agente/esp32.py --modo maqueta          # configura D=0.20, VMIN=0, LIM=1, INC=0.1, DBG=1
  python3 agente/esp32.py --modo campo            # envía comando CAMPO (D=3.0, VMIN=5, DBG=0)
  python3 agente/esp32.py --listar-puertos        # muestra puertos seriales disponibles
  python3 agente/esp32.py --reenviar              # reenvía sidecars .json pendientes
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import re
import signal
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

try:
    import serial
    from serial.tools import list_ports
except ImportError as exc:
    raise SystemExit(
        "✗ Falta pyserial. Instálalo con: sudo apt install python3-serial  (o pip install pyserial)"
    ) from exc

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [esp32] %(message)s")
log = logging.getLogger("argos.esp32")

RAIZ_REPO = Path(__file__).resolve().parent.parent
ENV_ARCHIVO = RAIZ_REPO / ".env"
ESTADOS_EV_VALIDOS = {"OK", "REVERSO", "INCIERTO", "FUERA_RANGO", "INCOMPLETO"}
PISTAS_USB_ESP32 = ("cp210", "ch340", "ch910", "ftdi", "esp32", "silicon labs", "usb", "acm")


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
    clave = _leer_env("ARGOS_CLAVE_AGENTE")
    if not clave:
        raise SystemExit(
            "✗ Falta ARGOS_CLAVE_AGENTE en .env o entorno.\n"
            "  Créala con: docker compose exec backend python -m app.claves crear agente OPERADOR"
        )
    return clave


# ------------------------------------------------------------------ parser puro de protocolo v0.2 (+ CUT2)


def parsear_linea_esp32(linea: str) -> dict | None:
    """Convierte una línea emitida por el firmware ESP32 v0.2 en un diccionario tipado."""
    texto = linea.strip()
    if not texto:
        return None
    partes = [p.strip() for p in texto.split(",")]
    cabecera = partes[0].upper()

    if cabecera == "EV" and len(partes) >= 9:
        estado = partes[2].upper()
        if estado not in ESTADOS_EV_VALIDOS:
            return None
        try:
            return {
                "tipo": "EV",
                "id_esp32": int(partes[1]),
                "estado": estado,
                "t1_us": int(partes[3]),
                "t2_us": int(partes[4]),
                "dt_us": int(partes[5]),
                "velocidad_kmh": float(partes[6]),
                "dur1_us": int(partes[7]),
                "dur2_us": int(partes[8]),
            }
        except ValueError:
            return None

    if cabecera == "DBG" and len(partes) >= 8:
        try:
            return {
                "tipo": "DBG",
                "id_esp32": int(partes[1]),
                "v_entrada_kmh": float(partes[2]),
                "v_salida_kmh": float(partes[3]),
                "dif_pct": float(partes[4]),
                "l1_cm": float(partes[5]),
                "l2_cm": float(partes[6]),
                "exceso": int(partes[7]) != 0,
            }
        except ValueError:
            return None

    if cabecera == "CUT2" and len(partes) >= 2:
        try:
            return {"tipo": "CUT2", "t2_us": int(partes[1])}
        except ValueError:
            return None

    if cabecera == "FALLA" and len(partes) >= 2:
        objetivo = partes[1].upper()
        return {"tipo": "FALLA", "objetivo": objetivo}

    if cabecera == "INFO" and len(partes) >= 2:
        sub = partes[1].upper()
        if sub == "ARGOS_FW" and len(partes) >= 3:
            return {"tipo": "FW", "version": partes[2]}

        if sub == "CONFIG":
            pares: dict[str, str] = {}
            for trozo in partes[2:]:
                if "=" in trozo:
                    k, _, v = trozo.partition("=")
                    pares[k.strip().upper()] = v.strip()
            try:
                return {
                    "tipo": "CONFIG",
                    "distancia_m": float(pares["D"]) if "D" in pares else None,
                    "v_min_kmh": float(pares["VMIN"]) if "VMIN" in pares else None,
                    "v_max_kmh": float(pares["VMAX"]) if "VMAX" in pares else None,
                    "limite_kmh": float(pares["LIM"]) if "LIM" in pares else None,
                    "incertidumbre_kmh": float(pares["INC"]) if "INC" in pares else None,
                    "modo_dbg": (int(pares["DBG"]) != 0) if "DBG" in pares else None,
                }
            except ValueError:
                return None

        if sub == "LISTO":
            return {"tipo": "LISTO", "mensaje": ",".join(partes[2:])}

        if sub == "RECUPERADO":
            return {"tipo": "RECUPERADO"}

        if sub == "ADVERTENCIA":
            msg = ",".join(partes[2:])
            m1 = re.search(r"B1=(\d)", msg, re.IGNORECASE)
            m2 = re.search(r"B2=(\d)", msg, re.IGNORECASE)
            return {
                "tipo": "ADVERTENCIA",
                "b1_cortada": (m1.group(1) == "1") if m1 else None,
                "b2_cortada": (m2.group(1) == "1") if m2 else None,
                "mensaje": msg,
            }

        return {"tipo": "INFO", "subtipo": sub, "mensaje": ",".join(partes[2:])}

    return None


def normalizar_tiempos_us(t1_us: int, t2_us: int, dt_us: int) -> tuple[int, int]:
    """Asegura `t2_us > t1_us` y `t2_us - t1_us == dt_us`, absorbiendo desborde de micros() 32-bit."""
    if dt_us <= 0:
        raise ValueError(f"dt_us debe ser positivo (recibido: {dt_us})")
    if t2_us > t1_us and (t2_us - t1_us) == dt_us:
        return t1_us, t2_us
    return t1_us, t1_us + dt_us


def resolver_puerto_serial(puerto_explicito: str = "") -> str | None:
    """Devuelve el puerto USB serial del ESP32 (`/dev/ttyUSB*` o `/dev/ttyACM*`)."""
    if puerto_explicito.strip():
        ruta = puerto_explicito.strip()
        return ruta if Path(ruta).exists() else None

    candidatos: list[tuple[int, str]] = []
    for p in list_ports.comports():
        dev = p.device or ""
        # Evitar puertos seriales internos de la placa base (/dev/ttyS*)
        if dev.startswith("/dev/ttyS"):
            continue
        meta = f"{dev} {p.description or ''} {p.manufacturer or ''} {p.hwid or ''}".lower()
        prioridad = 10
        if dev.startswith("/dev/ttyUSB") or dev.startswith("/dev/ttyACM"):
            prioridad = 1
        if any(pista in meta for pista in ("cp210", "ch340", "ch910", "esp32", "silicon labs")):
            prioridad = 0
        elif not any(pista in meta for pista in PISTAS_USB_ESP32):
            continue
        candidatos.append((prioridad, dev))

    candidatos.sort(key=lambda item: (item[0], item[1]))
    return candidatos[0][1] if candidatos else None


# ------------------------------------------------------------------ configuración y servicio


@dataclass(frozen=True)
class ConfigEsp32:
    puerto: str = ""
    baudios: int = 115200
    api_url: str = "http://127.0.0.1:8000"
    camara_api_url: str = "http://127.0.0.1:8090"
    evidencias_dir: Path = RAIZ_REPO / "data" / "evidencias"
    ubicacion: str = "Av. Pacífico, UPIS Belén"
    enviar_incierto: str = "solo_exceso"  # solo_exceso | siempre | nunca
    desfase_ms: float | None = None
    sesion_id_fija: int | None = None
    comandos_iniciales: tuple[str, ...] = ()
    clave_api: str = ""


class ServicioEsp32:
    """Lector serial resiliente del ESP32 desacoplado de la cámara y del backend."""

    def __init__(self, cfg: ConfigEsp32) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._detener = threading.Event()
        self._cola_trabajo: queue.Queue[dict] = queue.Queue(maxsize=200)

        self._estado = "iniciando"  # iniciando | conectado | sin_conexion | falla
        self._puerto_actual: str | None = None
        self._firmware: str | None = None
        self._barrera1 = "sin_conexion"
        self._barrera2 = "sin_conexion"
        self._falla_activa: str | None = None
        self._config_fw: dict | None = None
        self._sesion_id: int | None = cfg.sesion_id_fija
        self._sesion_calibracion: tuple[float, float, float] | None = None
        self._error: str | None = "Buscando ESP32 por USB serial…"

        self._vehiculos_medidos = 0
        self._excesos_detectados = 0
        self._descartados_d1 = 0
        self._errores_captura = 0
        self._ultimo_error_captura: str | None = None

        self._ultimo_cut2: tuple[int, float] | None = None  # (t2_us, t_monotonic)
        self._ultimas_lecturas_por_id: dict[int, dict] = {}
        self._esperando_cmds_iniciales = bool(cfg.comandos_iniciales)
        self._hilos: list[threading.Thread] = []

    # ------------------------------------------------------------------ ciclo de vida

    def iniciar(self) -> None:
        for nombre, fn in (
            ("esp32-serial", self._bucle_serial),
            ("esp32-eventos", self._bucle_trabajo),
            ("esp32-estado", self._bucle_estado),
        ):
            hilo = threading.Thread(target=fn, name=nombre, daemon=True)
            hilo.start()
            self._hilos.append(hilo)

    def detener(self) -> None:
        self._detener.set()
        try:
            self._cola_trabajo.put_nowait({"tipo": "_DETENER"})
        except queue.Full:
            pass
        for hilo in self._hilos:
            hilo.join(timeout=2.5)

    # ------------------------------------------------------------------ estado

    def instantanea_estado(self) -> dict:
        with self._lock:
            return {
                "estado": self._estado,
                "puerto": self._puerto_actual,
                "baudios": self.cfg.baudios,
                "firmware": self._firmware,
                "barrera1": self._barrera1,
                "barrera2": self._barrera2,
                "falla_activa": self._falla_activa,
                "sesion_id": self._sesion_id,
                "config_fw": dict(self._config_fw) if self._config_fw else None,
                "vehiculos_medidos": self._vehiculos_medidos,
                "excesos_detectados": self._excesos_detectados,
                "descartados_d1": self._descartados_d1,
                "errores_captura": self._errores_captura,
                "ultimo_error_captura": self._ultimo_error_captura,
                "error": self._error,
            }

    def _marcar_sin_conexion(self, mensaje: str, puerto: str | None = None) -> None:
        with self._lock:
            cambio = self._estado != "sin_conexion" or self._error != mensaje
            self._estado = "sin_conexion"
            self._puerto_actual = puerto
            self._barrera1 = "sin_conexion"
            self._barrera2 = "sin_conexion"
            self._falla_activa = None
            self._error = mensaje
        if cambio:
            log.warning("ESP32 sin conexión: %s", mensaje)

    # ------------------------------------------------------------------ HTTP helpers

    def _llamar_backend(self, metodo: str, ruta: str, cuerpo: dict | None = None, timeout: float = 8.0) -> dict | list:
        datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
        req = urllib.request.Request(
            self.cfg.api_url.rstrip("/") + ruta,
            data=datos,
            method=metodo,
            headers={
                "Content-Type": "application/json",
                "X-Api-Key": self.cfg.clave_api,
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _capturar_camara(self, evento_id: str, t_corte_mono: float) -> dict:
        carga: dict = {
            "evento_id": evento_id,
            "t_monotonic": t_corte_mono,
            "anteriores": 2,
            "posteriores": 2,
        }
        if self.cfg.desfase_ms is not None:
            carga["desfase_ms"] = self.cfg.desfase_ms
        req = urllib.request.Request(
            self.cfg.camara_api_url.rstrip("/") + "/capturar",
            data=json.dumps(carga).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # ------------------------------------------------------------------ procesamiento de línea serial

    def _procesar_mensaje(self, msg: dict, t_mono: float) -> None:
        tipo = msg["tipo"]

        if tipo == "FW":
            with self._lock:
                self._firmware = msg["version"]
            log.info("Firmware ESP32 detectado: v%s", msg["version"])
            return

        if tipo == "CONFIG":
            cfg_fw = {k: v for k, v in msg.items() if k != "tipo"}
            with self._lock:
                self._config_fw = cfg_fw
                if self._falla_activa is None:
                    self._estado = "conectado"
                    self._error = None
                if self._barrera1 == "sin_conexion":
                    self._barrera1 = "activa"
                if self._barrera2 == "sin_conexion":
                    self._barrera2 = "activa"
            log.info(
                "Configuración ESP32: D=%s m, VMIN=%s, VMAX=%s, LIM=%s, INC=%s, DBG=%s",
                cfg_fw.get("distancia_m"),
                cfg_fw.get("v_min_kmh"),
                cfg_fw.get("v_max_kmh"),
                cfg_fw.get("limite_kmh"),
                cfg_fw.get("incertidumbre_kmh"),
                cfg_fw.get("modo_dbg"),
            )
            if not self._esperando_cmds_iniciales:
                self._encolar({"tipo": "SINCRONIZAR_SESION", "config_fw": cfg_fw})
            return

        if tipo == "LISTO":
            with self._lock:
                self._estado = "conectado"
                self._barrera1 = "activa"
                self._barrera2 = "activa"
                self._falla_activa = None
                self._error = None
            log.info("ESP32 listo: %s", msg.get("mensaje", "ambos haces recibidos"))
            return

        if tipo == "ADVERTENCIA":
            with self._lock:
                if msg.get("b1_cortada") is True:
                    self._barrera1 = "advertencia"
                if msg.get("b2_cortada") is True:
                    self._barrera2 = "advertencia"
                self._error = f"Advertencia al iniciar: {msg.get('mensaje', '')}"
            log.warning("ESP32 advertencia: %s", msg.get("mensaje"))
            return

        if tipo == "FALLA":
            obj = msg["objetivo"]
            with self._lock:
                self._estado = "falla"
                self._falla_activa = obj
                self._barrera1 = "falla" if "B1" in obj else "activa"
                self._barrera2 = "falla" if "B2" in obj else "activa"
                self._error = f"Haz obstruido o desalineado por más de 2 s ({obj})"
            log.warning("FALLA de barrera reportada por ESP32: %s", obj)
            return

        if tipo == "RECUPERADO":
            with self._lock:
                self._estado = "conectado"
                self._falla_activa = None
                self._barrera1 = "activa"
                self._barrera2 = "activa"
                self._error = None
            log.info("Barreras recuperadas (INFO,RECUPERADO)")
            return

        if tipo == "CUT2":
            with self._lock:
                self._ultimo_cut2 = (int(msg["t2_us"]), t_mono)
            return

        if tipo == "EV":
            ahora_utc = datetime.now(timezone.utc).isoformat()
            with self._lock:
                cut2 = self._ultimo_cut2
                self._ultimo_cut2 = None
                cfg_fw = dict(self._config_fw) if self._config_fw else {}

            if cut2 is not None and cut2[0] == msg["t2_us"] and (t_mono - cut2[1]) <= 5.0:
                t_corte_mono = cut2[1]
                fuente_tiempo = "cut2"
            elif msg["dur2_us"] > 0:
                t_corte_mono = t_mono - (msg["dur2_us"] / 1_000_000.0)
                fuente_tiempo = "dur2"
            else:
                t_corte_mono = t_mono
                fuente_tiempo = "ev"

            limite = float(cfg_fw.get("limite_kmh") or 40.0)
            inc = float(cfg_fw.get("incertidumbre_kmh") or 1.0)
            umbral = limite + inc
            est = msg["estado"]
            vel = float(msg["velocidad_kmh"])
            es_exceso = est == "OK" and vel > umbral

            registrar_incierto = False
            if est == "INCIERTO" and msg["dt_us"] > 0:
                if self.cfg.enviar_incierto == "siempre":
                    registrar_incierto = True
                elif self.cfg.enviar_incierto == "solo_exceso" and vel > umbral:
                    registrar_incierto = True

            debe_registrar = es_exceso or registrar_incierto
            with self._lock:
                if est in ("OK", "INCIERTO"):
                    self._vehiculos_medidos += 1
                if es_exceso:
                    self._excesos_detectados += 1
                if not debe_registrar:
                    self._descartados_d1 += 1

            self._encolar({
                "tipo": "EV",
                "ev": msg,
                "t_corte_mono": t_corte_mono,
                "fuente_tiempo": fuente_tiempo,
                "ocurrido_en": ahora_utc,
                "es_exceso": es_exceso,
                "debe_registrar": debe_registrar,
                "umbral": umbral,
            })
            return

        if tipo == "DBG":
            self._encolar({"tipo": "DBG", "dbg": msg})
            return

        if tipo == "INFO":
            log.info("ESP32 %s: %s", msg.get("subtipo"), msg.get("mensaje"))

    def _encolar(self, tarea: dict) -> None:
        try:
            self._cola_trabajo.put_nowait(tarea)
        except queue.Full:
            log.warning("Cola interna de eventos llena; descartando tarea %s", tarea.get("tipo"))

    # ------------------------------------------------------------------ hilo 1: lectura USB serial

    def _bucle_serial(self) -> None:
        log.info(
            "Iniciando lector serial ESP32 (puerto=%s, baudios=%d, incierto=%s)",
            self.cfg.puerto or "auto", self.cfg.baudios, self.cfg.enviar_incierto,
        )
        while not self._detener.is_set():
            puerto = resolver_puerto_serial(self.cfg.puerto)
            if not puerto:
                self._marcar_sin_conexion(
                    "No se encontró el ESP32 en /dev/ttyUSB* ni /dev/ttyACM*. Conecte el cable USB."
                )
                self._detener.wait(2.0)
                continue

            ser = None
            try:
                ser = serial.Serial(puerto, self.cfg.baudios, timeout=0.5)
            except PermissionError:
                self._marcar_sin_conexion(
                    f"Sin permiso en {puerto}. Ejecute: sudo usermod -aG dialout $USER y reinicie sesión.",
                    puerto=puerto,
                )
                self._detener.wait(4.0)
                continue
            except (serial.SerialException, OSError) as exc:
                self._marcar_sin_conexion(f"No se pudo abrir {puerto}: {exc}", puerto=puerto)
                self._detener.wait(2.0)
                continue

            with self._lock:
                self._puerto_actual = puerto
                self._estado = "conectado"
                self._error = None
            log.info("Puerto serial %s abierto a %d baudios", puerto, self.cfg.baudios)

            t_apertura = time.monotonic()
            consulto_config = False
            comandos_enviados = False
            self._esperando_cmds_iniciales = bool(self.cfg.comandos_iniciales)

            try:
                while not self._detener.is_set():
                    bruto = ser.readline()
                    t_lectura = time.monotonic()

                    if bruto:
                        linea = bruto.decode("utf-8", errors="ignore").strip()
                        msg = parsear_linea_esp32(linea)
                        if msg is not None:
                            self._procesar_mensaje(msg, t_lectura)
                    else:
                        # Si el ESP32 no se reinició al abrir (o ya pasó el banner), pedir INFO,CONFIG
                        with self._lock:
                            tiene_cfg = self._config_fw is not None
                        if not tiene_cfg and not consulto_config and (t_lectura - t_apertura) >= 1.6:
                            ser.write(b"?\n")
                            ser.flush()
                            consulto_config = True

                    # Aplicar comandos iniciales (--modo maqueta|campo o overrides CLI) tras recibir config/banner
                    if self.cfg.comandos_iniciales and not comandos_enviados:
                        with self._lock:
                            listo_para_cmd = self._config_fw is not None or (t_lectura - t_apertura) >= 2.2
                        if listo_para_cmd:
                            for cmd in self.cfg.comandos_iniciales:
                                log.info("Enviando comando al ESP32: %s", cmd)
                                ser.write((cmd.strip() + "\n").encode("ascii"))
                                ser.flush()
                                time.sleep(0.08)
                            # Esperar y descartar las respuestas intermedias de INFO,CONFIG antes de consultar la final
                            time.sleep(0.25)
                            ser.reset_input_buffer()
                            self._esperando_cmds_iniciales = False
                            ser.write(b"?\n")
                            ser.flush()
                            comandos_enviados = True
            except (serial.SerialException, OSError) as exc:
                self._marcar_sin_conexion(f"Conexión serial perdida en {puerto}: {exc}", puerto=puerto)
            finally:
                try:
                    ser.close()
                except Exception:
                    pass

            if not self._detener.is_set():
                self._detener.wait(2.0)

    # ------------------------------------------------------------------ hilo 2: D1 + captura 5 cuadros + backend

    def _asegurar_sesion(self, cfg_fw: dict | None) -> int | None:
        if self.cfg.sesion_id_fija is not None:
            return self.cfg.sesion_id_fija

        distancia = float((cfg_fw or {}).get("distancia_m") or 3.0)
        limite = float((cfg_fw or {}).get("limite_kmh") or 40.0)
        inc = float((cfg_fw or {}).get("incertidumbre_kmh") or 1.0)
        objetivo = (round(distancia, 3), round(limite, 1), round(inc, 2))

        with self._lock:
            if self._sesion_id is not None and self._sesion_calibracion == objetivo:
                return self._sesion_id

        try:
            sesiones = self._llamar_backend("GET", "/api/sesiones")
            if isinstance(sesiones, list):
                for s in sesiones:
                    if s.get("cerrada_en") is not None:
                        continue
                    cal = (
                        round(float(s["distancia_m"]), 3),
                        round(float(s["limite_kmh"]), 1),
                        round(float(s["incertidumbre_kmh"]), 2),
                    )
                    if cal == objetivo:
                        sid = int(s["id"])
                        with self._lock:
                            self._sesion_id = sid
                            self._sesion_calibracion = objetivo
                        log.info("Usando sesión abierta #%d (D=%.3f m, LIM=%.1f, INC=%.2f)", sid, *objetivo)
                        return sid

            ubicacion = self.cfg.ubicacion
            if distancia < 1.0 and "maqueta" not in ubicacion.lower():
                ubicacion = f"{ubicacion} (maqueta)"
            nueva = self._llamar_backend(
                "POST",
                "/api/sesiones",
                {
                    "ubicacion": ubicacion,
                    "distancia_m": objetivo[0],
                    "limite_kmh": objetivo[1],
                    "incertidumbre_kmh": objetivo[2],
                    "latencia_camara_ms": self.cfg.desfase_ms if self.cfg.desfase_ms is not None else 0.0,
                },
            )
            sid = int(nueva["id"])
            with self._lock:
                self._sesion_id = sid
                self._sesion_calibracion = objetivo
            log.info("Sesión #%d abierta sincronizada con ESP32 (D=%.3f m, LIM=%.1f, INC=%.2f)", sid, *objetivo)
            return sid
        except Exception as exc:
            log.warning("No se pudo sincronizar sesión en backend: %s", exc)
            return None

    def _publicar_lectura(self, lectura: dict) -> None:
        try:
            self._llamar_backend("POST", "/api/esp32/lectura", lectura, timeout=4.0)
        except Exception as exc:
            log.debug("No se pudo enviar lectura en vivo al backend: %s", exc)

    def _enviar_sidecar(self, sidecar: Path) -> bool:
        carga = json.loads(sidecar.read_text(encoding="utf-8"))
        try:
            r = self._llamar_backend("POST", "/api/eventos", carga, timeout=10.0)
        except urllib.error.HTTPError as exc:
            detalle = exc.read().decode("utf-8", errors="ignore")
            log.error("Backend rechazó evento %s (%s): %s", carga["id"][:8], exc.code, detalle)
            if 400 <= exc.code < 500:
                sidecar.rename(sidecar.with_suffix(".rechazado.json"))
            return False
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log.warning("Evento %s pendiente (backend no disponible: %s)", carga["id"][:8], exc)
            return False
        sidecar.rename(sidecar.with_suffix(".enviado.json"))
        log.info(
            "✓ Evento %s registrado: %.2f km/h → %s (%d fotos)",
            r["id"][:8], float(r["velocidad_kmh"]), r["estado"], len(carga["evidencias"]),
        )
        return True

    def _procesar_evento_d1(self, tarea: dict) -> None:
        ev = tarea["ev"]
        est = ev["estado"]
        dur1_ms = round(ev["dur1_us"] / 1000.0, 2) if ev["dur1_us"] > 0 else None
        dur2_ms = round(ev["dur2_us"] / 1000.0, 2) if ev["dur2_us"] > 0 else None

        lectura = {
            "id_esp32": ev["id_esp32"],
            "estado": est,
            "velocidad_kmh": round(float(ev["velocidad_kmh"]), 2),
            "dt_us": int(ev["dt_us"]),
            "dur1_ms": dur1_ms,
            "dur2_ms": dur2_ms,
            "exceso": bool(tarea["es_exceso"]),
            "evento_id": None,
            "captura_ok": None,
            "fuente_tiempo": tarea["fuente_tiempo"],
            "ocurrido_en": tarea["ocurrido_en"],
        }
        self._ultimas_lecturas_por_id[ev["id_esp32"]] = dict(lectura)
        if len(self._ultimas_lecturas_por_id) > 25:
            primero = next(iter(self._ultimas_lecturas_por_id))
            self._ultimas_lecturas_por_id.pop(primero, None)

        # Publicar telemetría inmediata para que el velocímetro responda al instante
        self._publicar_lectura(lectura)

        if not tarea["debe_registrar"]:
            log.info(
                "Cruce #%d [%s] %.2f km/h (umbral %.1f) → solo telemetría",
                ev["id_esp32"], est, ev["velocidad_kmh"], tarea["umbral"],
            )
            return

        with self._lock:
            cfg_fw = dict(self._config_fw) if self._config_fw else None
        sesion_id = self._asegurar_sesion(cfg_fw)
        if sesion_id is None:
            log.warning("Sin sesión activa en backend para registrar exceso #%d", ev["id_esp32"])
            return

        evento_id = str(uuid.uuid4())
        try:
            captura = self._capturar_camara(evento_id, tarea["t_corte_mono"])
        except Exception as exc:
            msg_err = f"Cámara no disponible al capturar exceso #{ev['id_esp32']}: {exc}"
            with self._lock:
                self._errores_captura += 1
                self._ultimo_error_captura = msg_err
            log.warning("⚠ %s (el lector ESP32 sigue operando)", msg_err)
            # Registro local de diagnóstico para no perder rastro operativo
            carpeta_err = self.cfg.evidencias_dir / "sin_evidencia"
            carpeta_err.mkdir(parents=True, exist_ok=True)
            (carpeta_err / f"{evento_id}.json").write_text(
                json.dumps({"evento_id": evento_id, "ev": ev, "error": msg_err, "ocurrido_en": tarea["ocurrido_en"]}, indent=2),
                encoding="utf-8",
            )
            lectura["captura_ok"] = False
            self._publicar_lectura(lectura)
            return

        with self._lock:
            self._ultimo_error_captura = None

        try:
            t1_us, t2_us = normalizar_tiempos_us(ev["t1_us"], ev["t2_us"], ev["dt_us"])
        except ValueError as exc:
            log.warning("Descartado cruce #%d por tiempos inválidos: %s", ev["id_esp32"], exc)
            return

        motivo_incierto = "Corte múltiple de barreras (ESP32 INCIERTO)" if est == "INCIERTO" else None
        carga_evento = {
            "id": evento_id,
            "sesion_id": sesion_id,
            "t1_us": t1_us,
            "t2_us": t2_us,
            "ocurrido_en": tarea["ocurrido_en"],
            "duracion_corte_ms": dur2_ms if dur2_ms is not None else dur1_ms,
            "motivo_incierto": motivo_incierto,
            "evidencias": captura["evidencias"],
        }

        ruta_primera = self.cfg.evidencias_dir / captura["evidencias"][0]["ruta"]
        sidecar = ruta_primera.with_name(f"{evento_id}.json")
        sidecar.write_text(json.dumps(carga_evento, indent=2), encoding="utf-8")

        enviado = self._enviar_sidecar(sidecar)
        lectura["evento_id"] = evento_id
        lectura["captura_ok"] = True
        self._ultimas_lecturas_por_id[ev["id_esp32"]] = dict(lectura)
        self._publicar_lectura(lectura)
        if captura.get("fuera_de_ventana"):
            log.warning(
                "Evento %s capturado fuera de ventana ideal (Δt0=%.1f ms, fuente=%s)",
                evento_id[:8], captura.get("delta_central_ms") or 0.0, tarea["fuente_tiempo"],
            )
        elif not enviado:
            log.info("Sidecar %s quedó pendiente para reenvío automático", sidecar.name)

    def _bucle_trabajo(self) -> None:
        while not self._detener.is_set():
            try:
                tarea = self._cola_trabajo.get(timeout=0.5)
            except queue.Empty:
                continue
            tipo = tarea.get("tipo")
            if tipo == "_DETENER":
                break
            try:
                if tipo == "SINCRONIZAR_SESION":
                    self._asegurar_sesion(tarea.get("config_fw"))
                elif tipo == "EV":
                    self._procesar_evento_d1(tarea)
                elif tipo == "DBG":
                    dbg = tarea["dbg"]
                    prev = self._ultimas_lecturas_por_id.get(dbg["id_esp32"])
                    if prev is not None:
                        actualizada = {
                            **prev,
                            "v_salida_kmh": dbg["v_salida_kmh"],
                            "dif_pct": dbg["dif_pct"],
                            "l1_cm": dbg["l1_cm"],
                            "l2_cm": dbg["l2_cm"],
                        }
                        self._ultimas_lecturas_por_id[dbg["id_esp32"]] = actualizada
                        self._publicar_lectura(actualizada)
            except Exception:
                log.exception("Error inesperado procesando tarea %s", tipo)

    # ------------------------------------------------------------------ hilo 3: heartbeat + reenvío sidecars

    def _reenviar_pendientes(self) -> None:
        if not self.cfg.evidencias_dir.is_dir():
            return
        pendientes = [
            p for p in self.cfg.evidencias_dir.rglob("*.json")
            if not p.name.endswith(".enviado.json")
            and not p.name.endswith(".rechazado.json")
            and "sin_evidencia" not in p.parts
        ]
        for s in sorted(pendientes):
            if self._detener.is_set():
                break
            self._enviar_sidecar(s)

    def _bucle_estado(self) -> None:
        aviso_red = False
        ultimo_reenvio = 0.0
        while not self._detener.is_set():
            try:
                self._llamar_backend("POST", "/api/esp32/estado", self.instantanea_estado(), timeout=4.0)
                aviso_red = False
                ahora = time.monotonic()
                if ahora - ultimo_reenvio >= 15.0:
                    ultimo_reenvio = ahora
                    self._reenviar_pendientes()
            except urllib.error.HTTPError as exc:
                detalle = exc.read().decode("utf-8", errors="ignore")
                log.error("Backend rechazó telemetría ESP32 (%s): %s", exc.code, detalle)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if not aviso_red:
                    log.warning("Backend no disponible en %s (%s). Reintentando…", self.cfg.api_url, exc)
                    aviso_red = True
            self._detener.wait(2.0)


def _construir_comandos_iniciales(args: argparse.Namespace) -> tuple[str, ...]:
    cmds: list[str] = []
    if args.modo == "campo":
        cmds.append("CAMPO")
    elif args.modo == "maqueta":
        cmds.extend(["D=0.20", "VMIN=0", "LIM=1", "INC=0.1", "DBG=1"])
    if args.distancia is not None:
        cmds.append(f"D={args.distancia:.4f}")
    if args.vmin is not None:
        cmds.append(f"VMIN={args.vmin:.1f}")
    if args.limite is not None:
        cmds.append(f"LIM={args.limite:.1f}")
    if args.incertidumbre is not None:
        cmds.append(f"INC={args.incertidumbre:.2f}")
    return tuple(cmds)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--puerto", default=_leer_env("ESP32_PUERTO", ""), help="Puerto serial (vacío = auto-detectar)")
    p.add_argument("--baudios", type=int, default=int(_leer_env("ESP32_BAUDIOS", "115200")))
    p.add_argument("--api", default=_leer_env("API_URL", "http://127.0.0.1:8000"))
    p.add_argument(
        "--camara-api",
        default=f"http://127.0.0.1:{_leer_env('CAMARA_CONTROL_PUERTO', '8090')}",
    )
    p.add_argument("--evidencias", default=_leer_env("EVIDENCIAS_DIR", str(RAIZ_REPO / "data" / "evidencias")))
    p.add_argument("--ubicacion", default=_leer_env("ESP32_UBICACION", "Av. Pacífico, UPIS Belén"))
    p.add_argument(
        "--enviar-incierto",
        choices=("solo_exceso", "siempre", "nunca"),
        default=_leer_env("ESP32_ENVIAR_INCIERTO", "solo_exceso"),
    )
    p.add_argument("--desfase-ms", type=float, default=None, help="Sobrescribe desfase de cámara (ms)")
    p.add_argument("--sesion", type=int, default=None, help="Usar ID de sesión abierta específica")
    p.add_argument("--modo", choices=("maqueta", "campo"), default=None, help="Aplica preset al ESP32 al conectar")
    p.add_argument("--distancia", type=float, default=None, help="Envía D=<m> al ESP32 al conectar")
    p.add_argument("--limite", type=float, default=None, help="Envía LIM=<km/h> al ESP32 al conectar")
    p.add_argument("--incertidumbre", type=float, default=None, help="Envía INC=<km/h> al ESP32 al conectar")
    p.add_argument("--vmin", type=float, default=None, help="Envía VMIN=<km/h> al ESP32 al conectar")
    p.add_argument("--listar-puertos", action="store_true", help="Muestra los puertos seriales detectados y sale")
    p.add_argument("--reenviar", action="store_true", help="Reenvía sidecars .json pendientes y sale")
    args = p.parse_args()

    if args.listar_puertos:
        puertos = list(list_ports.comports())
        if not puertos:
            print("No se detectaron puertos seriales.")
        for info in puertos:
            print(f"  {info.device:<16} {info.description} ({info.hwid})")
        elegido = resolver_puerto_serial(args.puerto)
        print(f"Auto-selección ESP32: {elegido or 'ninguno'}")
        return

    cfg = ConfigEsp32(
        puerto=args.puerto,
        baudios=args.baudios,
        api_url=args.api,
        camara_api_url=args.camara_api,
        evidencias_dir=Path(args.evidencias).resolve(),
        ubicacion=args.ubicacion,
        enviar_incierto=args.enviar_incierto,
        desfase_ms=args.desfase_ms,
        sesion_id_fija=args.sesion,
        comandos_iniciales=_construir_comandos_iniciales(args),
        clave_api=_leer_clave_api(),
    )

    servicio = ServicioEsp32(cfg)
    if args.reenviar:
        servicio._reenviar_pendientes()
        return

    servicio.iniciar()
    detener_main = threading.Event()

    def _salir(_sig, _frame) -> None:
        detener_main.set()

    signal.signal(signal.SIGTERM, _salir)
    signal.signal(signal.SIGINT, _salir)

    try:
        while not detener_main.is_set():
            detener_main.wait(0.5)
    finally:
        log.info("Deteniendo servicio serial ESP32…")
        servicio.detener()


if __name__ == "__main__":
    main()
