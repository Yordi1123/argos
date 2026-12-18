"""Endpoints de telemetría en tiempo real del microcontrolador ESP32 y barreras láser.

- El agente serial en el host (`agente/esp32.py`) reporta el estado de conexión/barreras en
  `POST /api/esp32/estado` y cada lectura vehicular en `POST /api/esp32/lectura` autenticándose
  con `X-Api-Key` (rol `OPERADOR`).
- Las lecturas de tránsito bajo el límite o descartadas por D1 se mantienen únicamente en memoria
  RAM para supervisión en vivo (sin almacenarse en PostgreSQL, Ley N.° 29733). Los excesos reales
  se registran mediante `POST /api/eventos` con su evidencia fotográfica sellada por SHA-256.
- El panel web consulta `GET /api/esp32/estado` únicamente con sesión `HttpOnly` activa.
"""
from __future__ import annotations

import collections
import threading
import time
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..auth import OPERADOR, ROLES_PERSONAS, Actor, requiere

router = APIRouter(prefix="/api/esp32", tags=["esp32"])

TIMEOUT_SERVICIO_S = 6.0
MAX_HISTORIAL_LECTURAS = 16


class ConfigFirmwareEntrada(BaseModel):
    distancia_m: float | None = Field(default=None, gt=0.0, le=50.0)
    v_min_kmh: float | None = Field(default=None, ge=0.0, le=200.0)
    v_max_kmh: float | None = Field(default=None, gt=0.0, le=300.0)
    limite_kmh: float | None = Field(default=None, gt=0.0, le=150.0)
    incertidumbre_kmh: float | None = Field(default=None, ge=0.0, le=20.0)
    modo_dbg: bool | None = None


class EstadoEsp32Entrada(BaseModel):
    estado: Literal["conectado", "sin_conexion", "falla", "iniciando"]
    puerto: str | None = Field(default=None, max_length=64)
    baudios: int = Field(default=115200, ge=9600, le=2_000_000)
    firmware: str | None = Field(default=None, max_length=32)
    barrera1: Literal["activa", "falla", "advertencia", "sin_conexion"] = "sin_conexion"
    barrera2: Literal["activa", "falla", "advertencia", "sin_conexion"] = "sin_conexion"
    falla_activa: str | None = Field(default=None, max_length=32)
    sesion_id: int | None = None
    config_fw: ConfigFirmwareEntrada | None = None
    vehiculos_medidos: int = Field(default=0, ge=0)
    excesos_detectados: int = Field(default=0, ge=0)
    descartados_d1: int = Field(default=0, ge=0)
    errores_captura: int = Field(default=0, ge=0)
    ultimo_error_captura: str | None = Field(default=None, max_length=300)
    error: str | None = Field(default=None, max_length=300)


class LecturaEsp32Entrada(BaseModel):
    id_esp32: int = Field(ge=0)
    estado: Literal["OK", "REVERSO", "INCIERTO", "FUERA_RANGO", "INCOMPLETO"]
    velocidad_kmh: float = Field(ge=0.0, le=500.0)
    dt_us: int = Field(ge=0)
    dur1_ms: float | None = Field(default=None, ge=0.0)
    dur2_ms: float | None = Field(default=None, ge=0.0)
    exceso: bool = False
    evento_id: str | None = Field(default=None, max_length=64)
    captura_ok: bool | None = None
    fuente_tiempo: Literal["cut2", "dur2", "ev"] | None = None
    v_salida_kmh: float | None = None
    dif_pct: float | None = None
    l1_cm: float | None = None
    l2_cm: float | None = None
    ocurrido_en: str = Field(max_length=64)


class CentroEsp32:
    """Almacén en RAM para el estado y últimas 16 lecturas en vivo del ESP32."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ultimo_reporte_mono: float = 0.0
        self._telemetria: dict = {
            "estado": "sin_conexion",
            "puerto": None,
            "baudios": 115200,
            "firmware": None,
            "barrera1": "sin_conexion",
            "barrera2": "sin_conexion",
            "falla_activa": None,
            "sesion_id": None,
            "config_fw": None,
            "vehiculos_medidos": 0,
            "excesos_detectados": 0,
            "descartados_d1": 0,
            "errores_captura": 0,
            "ultimo_error_captura": None,
            "error": "Servicio del ESP32 desconectado (ejecute python3 agente/esp32.py en la laptop)",
        }
        self._ultima_lectura: dict | None = None
        self._historial: collections.deque[dict] = collections.deque(maxlen=MAX_HISTORIAL_LECTURAS)

    def registrar_estado(self, datos: EstadoEsp32Entrada) -> dict:
        with self._lock:
            self._telemetria = datos.model_dump()
            self._ultimo_reporte_mono = time.monotonic()
            return {"ok": True}

    def registrar_lectura(self, datos: LecturaEsp32Entrada) -> dict:
        item = datos.model_dump()
        with self._lock:
            self._ultimo_reporte_mono = time.monotonic()
            # Si llega un complemento (p. ej. DBG o evento_id tras captura) para el mismo id_esp32, fusionar
            if self._historial and self._historial[-1].get("id_esp32") == item["id_esp32"]:
                previo = self._historial[-1]
                fusionado = {**previo}
                for clave, val in item.items():
                    if val is not None:
                        fusionado[clave] = val
                self._historial[-1] = fusionado
                self._ultima_lectura = fusionado
            else:
                self._historial.append(item)
                self._ultima_lectura = item
            return {"ok": True, "total_historial": len(self._historial)}

    def resumen_publico(self) -> dict:
        with self._lock:
            ahora = time.monotonic()
            conectado = self._ultimo_reporte_mono > 0 and (ahora - self._ultimo_reporte_mono) <= TIMEOUT_SERVICIO_S
            historial = list(self._historial)
            ultima = dict(self._ultima_lectura) if self._ultima_lectura is not None else None
            if not conectado:
                return {
                    "servicio_conectado": False,
                    "estado": "sin_conexion",
                    "puerto": None,
                    "baudios": int(self._telemetria.get("baudios") or 115200),
                    "firmware": self._telemetria.get("firmware"),
                    "barrera1": "sin_conexion",
                    "barrera2": "sin_conexion",
                    "falla_activa": None,
                    "sesion_id": self._telemetria.get("sesion_id"),
                    "config_fw": self._telemetria.get("config_fw"),
                    "vehiculos_medidos": int(self._telemetria.get("vehiculos_medidos") or 0),
                    "excesos_detectados": int(self._telemetria.get("excesos_detectados") or 0),
                    "descartados_d1": int(self._telemetria.get("descartados_d1") or 0),
                    "errores_captura": int(self._telemetria.get("errores_captura") or 0),
                    "ultimo_error_captura": self._telemetria.get("ultimo_error_captura"),
                    "ultima_lectura": ultima,
                    "historial": historial,
                    "error": "Servicio del ESP32 desconectado (ejecute python3 agente/esp32.py en la laptop)",
                }
            return {
                "servicio_conectado": True,
                **self._telemetria,
                "ultima_lectura": ultima,
                "historial": historial,
            }


centro = CentroEsp32()


@router.post("/estado")
def reportar_estado_esp32(
    datos: EstadoEsp32Entrada,
    _: Actor = Depends(requiere(OPERADOR, tipo="servicio")),
):
    """Telemetría periódica del servicio serial del ESP32."""
    return centro.registrar_estado(datos)


@router.post("/lectura")
def reportar_lectura_esp32(
    datos: LecturaEsp32Entrada,
    _: Actor = Depends(requiere(OPERADOR, tipo="servicio")),
):
    """Registra una lectura vehicular en vivo en el historial en memoria del panel."""
    return centro.registrar_lectura(datos)


@router.get("/estado")
def consultar_estado_esp32(_: Actor = Depends(requiere(*ROLES_PERSONAS, tipo="usuario"))):
    """Estado real del microcontrolador ESP32, barreras láser e historial reciente."""
    return centro.resumen_publico()
