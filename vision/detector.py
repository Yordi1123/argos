"""Fachada compatible del módulo de visión ARGOS.

Reexporta `AgenteVisionVial` como `DetectorPlacas` junto con las estructuras y constantes
públicas para conservar compatibilidad con llamadas directas y pruebas locales.
"""
from __future__ import annotations

import os

os.environ.setdefault("YOLO_CONFIG_DIR", "/tmp/Ultralytics")

try:
    from .agente import (
        ENCABEZADOS_IGNORADOS,
        FORMATO_PLACA_SIIV,
        IMGSZ_DEFECTO,
        MAPA_DIGITO_OCR,
        MODELO_VERSION_DEFECTO,
        UMBRAL_CONF_DEFECTO,
        AgenteVisionVial,
        CajaPlaca,
        PasoAgente,
        ResultadoDeteccion,
        normalizar_placa_peru,
    )
except ImportError:
    from agente import (  # type: ignore[no-redef]
        ENCABEZADOS_IGNORADOS,
        FORMATO_PLACA_SIIV,
        IMGSZ_DEFECTO,
        MAPA_DIGITO_OCR,
        MODELO_VERSION_DEFECTO,
        UMBRAL_CONF_DEFECTO,
        AgenteVisionVial,
        CajaPlaca,
        PasoAgente,
        ResultadoDeteccion,
        normalizar_placa_peru,
    )

DetectorPlacas = AgenteVisionVial

__all__ = [
    "AgenteVisionVial",
    "DetectorPlacas",
    "CajaPlaca",
    "PasoAgente",
    "ResultadoDeteccion",
    "IMGSZ_DEFECTO",
    "MODELO_VERSION_DEFECTO",
    "UMBRAL_CONF_DEFECTO",
    "FORMATO_PLACA_SIIV",
    "ENCABEZADOS_IGNORADOS",
    "MAPA_DIGITO_OCR",
    "normalizar_placa_peru",
]
