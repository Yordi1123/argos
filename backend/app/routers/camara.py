"""Endpoints de cámara en vivo ARGOS (telemetría, ingesta del host y stream MJPEG autenticado).

- El servicio de captura en el host (`agente/camara.py`) reporta estado en `POST /api/camara/estado`
  y, solo cuando hay espectadores activos en el panel, envía un único flujo reducido (640×360 JPEG)
  a `POST /api/camara/ingesta` usando su `X-Api-Key` (rol `OPERADOR`).
- El panel web consulta `GET /api/camara/estado` y consume `GET /api/camara/stream` únicamente
  detrás de la sesión `HttpOnly` del usuario, con límite estricto de espectadores simultáneos y
  revalidación periódica de sesión sin extender inactividad.
"""
from __future__ import annotations

import asyncio
import struct
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..auth import COOKIE, OPERADOR, ROLES_PERSONAS, Actor, requiere, sesion_vigente
from ..config import config

router = APIRouter(prefix="/api/camara", tags=["camara"])

TIMEOUT_SERVICIO_S = 6.0
TIMEOUT_CUADRO_S = 3.5
TIMEOUT_PRIMER_CUADRO_S = 5.0
MAX_BYTES_CUADRO = 300_000  # Tope defensivo para vista previa 640×360 (nunca 1080p)
INTERVALO_REVALIDACION_SESION_S = 25.0


class EstadoCamaraEntrada(BaseModel):
    estado: Literal["conectada", "sin_senal", "iniciando"]
    etiqueta: str = Field(max_length=64)
    dispositivo: str | None = Field(default=None, max_length=64)
    resolucion_captura: str | None = Field(default=None, max_length=32)
    fps_captura: float = Field(default=0.0, ge=0.0, le=240.0)
    resolucion_preview: str | None = Field(default=None, max_length=32)
    fps_preview: float = Field(default=0.0, ge=0.0, le=60.0)
    buffer_cuadros: int = Field(default=0, ge=0, le=1000)
    buffer_segundos: float = Field(default=0.0, ge=0.0, le=60.0)
    desfase_camara_ms: float = Field(default=0.0, ge=-5000.0, le=5000.0)
    transmitiendo: bool = False
    ultimo_cuadro_en: str | None = Field(default=None, max_length=64)
    error: str | None = Field(default=None, max_length=300)


class CentroCamara:
    """Concentrador en memoria: último cuadro JPEG + control de espectadores y señal."""

    def __init__(self) -> None:
        self._telemetria: dict = {
            "estado": "desconectada",
            "etiqueta": "CelularARGOS",
            "dispositivo": None,
            "resolucion_captura": None,
            "fps_captura": 0.0,
            "resolucion_preview": None,
            "fps_preview": 0.0,
            "buffer_cuadros": 0,
            "buffer_segundos": 0.0,
            "desfase_camara_ms": 0.0,
            "ultimo_cuadro_en": None,
            "error": "El servicio de captura de cámara no está conectado",
        }
        self._ultimo_reporte_mono: float = 0.0
        self._ultimo_jpeg: bytes | None = None
        self._ultimo_jpeg_mono: float = 0.0
        self._secuencia: int = 0
        self._espectadores: int = 0
        self._ingesta_id: int = 0
        self._ingesta_activa: bool = False
        self._cond_cuadro: asyncio.Condition | None = None
        self._evento_espectadores: asyncio.Event | None = None

    def _cond(self) -> asyncio.Condition:
        if self._cond_cuadro is None:
            self._cond_cuadro = asyncio.Condition()
        return self._cond_cuadro

    def _obtener_evento_espectadores(self) -> asyncio.Event:
        if self._evento_espectadores is None:
            self._evento_espectadores = asyncio.Event()
        return self._evento_espectadores

    def _notificar_espectadores(self) -> None:
        """Despierta a cualquier reporte de estado en espera (síncrono, seguro ante CancelledError)."""
        anterior = self._evento_espectadores
        self._evento_espectadores = asyncio.Event()
        if anterior is not None:
            anterior.set()

    @property
    def max_espectadores(self) -> int:
        return max(1, int(config.camara_max_espectadores))

    def servicio_conectado(self) -> bool:
        return self._ultimo_reporte_mono > 0 and (time.monotonic() - self._ultimo_reporte_mono) <= TIMEOUT_SERVICIO_S

    def camara_conectada(self) -> bool:
        return self.servicio_conectado() and self._telemetria.get("estado") == "conectada"

    def resumen_publico(self) -> dict:
        conectado = self.servicio_conectado()
        if not conectado:
            return {
                "servicio_conectado": False,
                "estado": "desconectada",
                "etiqueta": self._telemetria.get("etiqueta") or "CelularARGOS",
                "dispositivo": None,
                "resolucion_captura": None,
                "fps_captura": 0.0,
                "resolucion_preview": self._telemetria.get("resolucion_preview"),
                "fps_preview": 0.0,
                "buffer_cuadros": 0,
                "buffer_segundos": 0.0,
                "desfase_camara_ms": float(self._telemetria.get("desfase_camara_ms") or 0.0),
                "espectadores": self._espectadores,
                "max_espectadores": self.max_espectadores,
                "ultimo_cuadro_en": self._telemetria.get("ultimo_cuadro_en"),
                "error": "Servicio de captura desconectado (ejecute python3 agente/camara.py en la laptop)",
            }
        return {
            "servicio_conectado": True,
            "estado": self._telemetria["estado"],
            "etiqueta": self._telemetria["etiqueta"],
            "dispositivo": self._telemetria["dispositivo"],
            "resolucion_captura": self._telemetria["resolucion_captura"],
            "fps_captura": self._telemetria["fps_captura"],
            "resolucion_preview": self._telemetria["resolucion_preview"],
            "fps_preview": self._telemetria["fps_preview"],
            "buffer_cuadros": self._telemetria["buffer_cuadros"],
            "buffer_segundos": self._telemetria["buffer_segundos"],
            "desfase_camara_ms": self._telemetria["desfase_camara_ms"],
            "espectadores": self._espectadores,
            "max_espectadores": self.max_espectadores,
            "ultimo_cuadro_en": self._telemetria["ultimo_cuadro_en"],
            "error": self._telemetria["error"],
        }

    async def registrar_estado(self, datos: EstadoCamaraEntrada, esperar: float) -> dict:
        cond_cuadro = self._cond()
        self._telemetria = datos.model_dump()
        self._ultimo_reporte_mono = time.monotonic()

        if datos.estado != "conectada":
            async with cond_cuadro:
                cond_cuadro.notify_all()

        deseado = self._espectadores > 0 and datos.estado == "conectada"
        if esperar > 0 and datos.transmitiendo == deseado:
            ev = self._obtener_evento_espectadores()
            try:
                await asyncio.wait_for(ev.wait(), timeout=min(esperar, 5.0))
            except asyncio.TimeoutError:
                pass
            # Refrescar timestamp al terminar la espera larga para no marcar desconectado
            self._ultimo_reporte_mono = time.monotonic()

        return {
            "espectadores": self._espectadores,
            "max_espectadores": self.max_espectadores,
            "transmitir": self._espectadores > 0 and self._telemetria.get("estado") == "conectada",
        }

    async def publicar_cuadro(self, jpeg: bytes) -> None:
        cond_cuadro = self._cond()
        ahora = time.monotonic()
        self._ultimo_jpeg = jpeg
        self._ultimo_jpeg_mono = ahora
        self._ultimo_reporte_mono = ahora
        self._secuencia += 1
        async with cond_cuadro:
            cond_cuadro.notify_all()

    def agregar_espectador(self) -> int:
        if self._espectadores >= self.max_espectadores:
            raise HTTPException(
                429,
                f"Límite de espectadores alcanzado ({self.max_espectadores}/{self.max_espectadores})",
            )
        self._espectadores += 1
        self._notificar_espectadores()
        return self._espectadores

    def quitar_espectador(self) -> None:
        self._espectadores = max(0, self._espectadores - 1)
        self._notificar_espectadores()

    def secuencia_inicial_para_espectador(self) -> int:
        """Si hay un cuadro fresco (< 2 s) entregar de inmediato; si es viejo, esperar uno nuevo."""
        if self._ultimo_jpeg is not None and (time.monotonic() - self._ultimo_jpeg_mono) <= 2.0:
            return self._secuencia - 1
        return self._secuencia

    async def esperar_cuadro(self, ultima_seq: int, timeout: float) -> tuple[bytes | None, int]:
        cond_cuadro = self._cond()
        async with cond_cuadro:
            if self._secuencia > ultima_seq and self._ultimo_jpeg is not None:
                return self._ultimo_jpeg, self._secuencia
            try:
                await asyncio.wait_for(
                    cond_cuadro.wait_for(
                        lambda: (self._secuencia > ultima_seq and self._ultimo_jpeg is not None)
                        or not self.camara_conectada()
                    ),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                return None, ultima_seq
            if not self.camara_conectada():
                return None, ultima_seq
            if self._secuencia > ultima_seq and self._ultimo_jpeg is not None:
                return self._ultimo_jpeg, self._secuencia
            return None, ultima_seq

    def iniciar_ingesta(self) -> int:
        self._ingesta_id += 1
        self._ingesta_activa = True
        return self._ingesta_id

    async def finalizar_ingesta(self, mi_id: int) -> None:
        if mi_id == self._ingesta_id:
            self._ingesta_activa = False
            cond_cuadro = self._cond()
            async with cond_cuadro:
                cond_cuadro.notify_all()


centro = CentroCamara()


# ---------------------------------------------------------------- servicio de captura (host)

@router.post("/estado")
async def reportar_estado_camara(
    datos: EstadoCamaraEntrada,
    esperar: float = Query(0.0, ge=0.0, le=5.0),
    _: Actor = Depends(requiere(OPERADOR, tipo="servicio")),
):
    """Telemetría periódica del servicio de captura; responde si debe transmitir vista previa."""
    return await centro.registrar_estado(datos, esperar=esperar)


@router.post("/ingesta")
async def ingestar_vista_previa(
    request: Request,
    _: Actor = Depends(requiere(OPERADOR, tipo="servicio")),
):
    """Recibe el flujo binario chunked `[4 bytes longitud][JPEG]` (640×360) desde el host."""
    mi_id = centro.iniciar_ingesta()
    buffer = bytearray()
    cuadros = 0
    try:
        async for trozo in request.stream():
            if not trozo:
                continue
            buffer.extend(trozo)
            while len(buffer) >= 4:
                longitud = struct.unpack(">I", buffer[:4])[0]
                if longitud == 0:
                    del buffer[:4]
                    continue
                if longitud > MAX_BYTES_CUADRO:
                    raise HTTPException(
                        413,
                        f"El cuadro de vista previa ({longitud} B) supera el máximo permitido ({MAX_BYTES_CUADRO} B)",
                    )
                if len(buffer) < 4 + longitud:
                    break
                jpeg = bytes(buffer[4 : 4 + longitud])
                del buffer[: 4 + longitud]
                if len(jpeg) < 2 or jpeg[:2] != b"\xff\xd8":
                    raise HTTPException(422, "Formato de cuadro JPEG inválido")
                await centro.publicar_cuadro(jpeg)
                cuadros += 1
    finally:
        await centro.finalizar_ingesta(mi_id)
    return {"cuadros": cuadros}


# ---------------------------------------------------------------- panel web (personas con sesión)

@router.get("/estado")
def consultar_estado_camara(_: Actor = Depends(requiere(*ROLES_PERSONAS, tipo="usuario"))):
    """Estado real de la cámara virtual y del servicio de captura para el panel."""
    return centro.resumen_publico()


@router.get("/stream")
async def stream_camara(
    request: Request,
    _: Actor = Depends(requiere(*ROLES_PERSONAS, tipo="usuario")),
):
    """Flujo MJPEG en vivo (640×360), protegido por sesión y limitado a N espectadores."""
    if not centro.servicio_conectado():
        raise HTTPException(503, "El servicio de captura de cámara no está conectado")
    if not centro.camara_conectada():
        raise HTTPException(503, "Sin señal de cámara")

    token = request.cookies.get(COOKIE, "")
    centro.agregar_espectador()

    async def generar_mjpeg():
        try:
            ultima_seq = centro.secuencia_inicial_para_espectador()
            ultima_verificacion = time.monotonic()
            espera_inicial = True

            while True:
                if await request.is_disconnected():
                    break
                ahora = time.monotonic()
                if ahora - ultima_verificacion >= INTERVALO_REVALIDACION_SESION_S:
                    ultima_verificacion = ahora
                    if not await asyncio.to_thread(sesion_vigente, token):
                        break
                if not centro.camara_conectada():
                    break

                # Esperar en intervalos cortos de 0.5 s para detectar desconexión del navegador rápido
                limite = ahora + (TIMEOUT_PRIMER_CUADRO_S if espera_inicial else TIMEOUT_CUADRO_S)
                frame = None
                seq = ultima_seq
                while time.monotonic() < limite:
                    if await request.is_disconnected() or not centro.camara_conectada():
                        frame = None
                        break
                    restante = min(0.5, max(0.05, limite - time.monotonic()))
                    frame, seq = await centro.esperar_cuadro(ultima_seq, timeout=restante)
                    if frame is not None:
                        break

                if frame is None:
                    break

                espera_inicial = False
                ultima_seq = seq
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(frame)).encode("ascii") + b"\r\n\r\n"
                    + frame
                    + b"\r\n"
                )
        finally:
            centro.quitar_espectador()

    return StreamingResponse(
        generar_mjpeg(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
