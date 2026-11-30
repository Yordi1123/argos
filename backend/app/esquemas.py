from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class SesionNueva(BaseModel):
    ubicacion: str
    distancia_m: float = Field(gt=0, le=50)
    limite_kmh: float = Field(gt=0, le=150)
    incertidumbre_kmh: float = Field(default=1.0, ge=0, le=10)
    latencia_camara_ms: float | None = None


class EvidenciaEntrada(BaseModel):
    tipo: Literal["FOTO", "CLIP"] = "FOTO"
    ruta: str = Field(description="Ruta relativa dentro de la carpeta de evidencias")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    capturada_en: datetime


class EventoNuevo(BaseModel):
    """Lo envía el agente de captura DESPUÉS de guardar la evidencia en disco.

    El agente genera el `id`: si reenvía el mismo evento, no se duplica.
    """
    id: UUID | None = None
    sesion_id: int
    t1_us: int = Field(ge=0)
    t2_us: int = Field(ge=0)
    ocurrido_en: datetime
    duracion_corte_ms: float | None = None
    motivo_incierto: str | None = None
    evidencias: list[EvidenciaEntrada] = Field(min_length=1)

    @model_validator(mode="after")
    def orden_barreras(self):
        if self.t2_us <= self.t1_us:
            raise ValueError("t2 debe ser mayor que t1 (barrera 1 antes que barrera 2)")
        return self


class PasoAgenteEntrada(BaseModel):
    paso: int = Field(ge=1, le=20)
    observacion: str = Field(max_length=300)
    herramienta: str = Field(max_length=120)
    resultado: str = Field(max_length=300)
    confianza: float | None = Field(default=None, ge=0, le=1)
    ms: float = Field(default=0.0, ge=0)


class ResultadoAnalisis(BaseModel):
    """Lo envía el Agente Inteligente de Visión (o el simulador) al terminar un intento."""
    placa_candidata: str | None = Field(default=None, max_length=16)
    confianza: float | None = Field(default=None, ge=0, le=1)
    modelo_version: str | None = Field(default=None, max_length=80)
    error: str | None = Field(default=None, max_length=500)
    diagnostico: str | None = Field(default=None, max_length=80)
    escena: dict[str, object] = Field(default_factory=dict)
    pasos: list[PasoAgenteEntrada] = Field(default_factory=list, max_length=20)
    ambiguo: bool = False
    irrecuperable: bool = False


class RevisionNueva(BaseModel):
    """El revisor no viene aquí: se toma de la sesión (auth.requiere)."""
    decision: Literal["CONFIRMAR", "DESCARTAR", "MARCAR_INCIERTO"]
    placa_final: str | None = Field(default=None, max_length=10)
    comentario: str | None = Field(default=None, max_length=1000)


class EventoCreado(BaseModel):
    id: UUID
    velocidad_kmh: float
    estado: str


class PruebaVisionEntrada(BaseModel):
    """Imagen codificada en base64 para probar YOLOv11s + OCR en memoria desde el panel."""
    imagen_base64: str = Field(min_length=32, max_length=14_000_000)
