"""Memoria agéntica de dos niveles para el Agente Inteligente de Visión Vial.

1. Memoria de Corto Plazo (`MemoriaCortoPlazo`):
   Ventana deslizante por sesión de captura que modela las condiciones ambientales recientes
   (iluminación dominante, desenfoque, herramientas eficaces) para adaptar el Paso 1 del plan.
2. Memoria de Largo Plazo (`MemoriaLargoPlazo`):
   Conocimiento supervisado sincronizado desde PostgreSQL (`analisis` cruzado con `revisiones`),
   utilizado para autocalibrar la confianza reportada según la precisión empírica validada por humanos.
"""
from __future__ import annotations

import threading
import time
from collections import Counter, deque
from dataclasses import dataclass

VENTANA_SESION = 12
TTL_EPISODIO_S = 1800.0   # 30 minutos de vigencia para contexto ambiental de corto plazo
PRIOR_ACIERTOS = 8.0      # suavizado Bayesiano Beta(8, 1) -> prior inicial ~0.889 sin datos previos
PRIOR_TOTAL = 9.0


@dataclass(frozen=True)
class EpisodioSesion:
    instante: float
    condicion_luz: str
    desenfoque: str
    herramienta_exitosa: str | None


@dataclass(frozen=True)
class ContextoCortoPlazo:
    muestras_recientes: int
    regimen_luz_dominante: str | None
    desenfoque_frecuente: bool
    herramienta_preferida: str | None


class MemoriaCortoPlazo:
    """Contexto ambiental reciente por sesión de captura (seguro entre hilos)."""

    def __init__(self, maxlen: int = VENTANA_SESION, ttl_s: float = TTL_EPISODIO_S) -> None:
        self._maxlen = maxlen
        self._ttl_s = ttl_s
        self._candado = threading.Lock()
        self._sesiones: dict[str, deque[EpisodioSesion]] = {}

    def _clave(self, sesion_id: int | str | None) -> str:
        return f"sesion:{sesion_id}" if sesion_id is not None else "interactivo"

    def _podar(self, cola: deque[EpisodioSesion], ahora: float) -> None:
        while cola and (ahora - cola[0].instante) > self._ttl_s:
            cola.popleft()

    def consultar(self, sesion_id: int | str | None = None) -> ContextoCortoPlazo:
        ahora = time.monotonic()
        with self._candado:
            cola = self._sesiones.get(self._clave(sesion_id))
            if not cola:
                return ContextoCortoPlazo(0, None, False, None)
            self._podar(cola, ahora)
            episodios = list(cola)

        n = len(episodios)
        if n < 2:
            return ContextoCortoPlazo(n, None, False, None)

        luces = Counter(e.condicion_luz for e in episodios)
        luz_top, conteo_luz = luces.most_common(1)[0]
        regimen = luz_top if (conteo_luz / n) >= 0.60 else None

        borrosos = sum(1 for e in episodios if e.desenfoque in ("MODERADO", "ALTO"))
        desenfoque_frecuente = (borrosos / n) >= 0.50

        herramientas = Counter(
            e.herramienta_exitosa
            for e in episodios
            if e.herramienta_exitosa and e.herramienta_exitosa != "estandar_800"
        )
        preferida = None
        if herramientas:
            h_top, h_cnt = herramientas.most_common(1)[0]
            if h_cnt >= 2:
                preferida = h_top

        return ContextoCortoPlazo(
            muestras_recientes=n,
            regimen_luz_dominante=regimen,
            desenfoque_frecuente=desenfoque_frecuente,
            herramienta_preferida=preferida,
        )

    def registrar(
        self,
        sesion_id: int | str | None,
        condicion_luz: str,
        desenfoque: str,
        herramienta_exitosa: str | None,
    ) -> None:
        ahora = time.monotonic()
        clave = self._clave(sesion_id)
        with self._candado:
            cola = self._sesiones.setdefault(clave, deque(maxlen=self._maxlen))
            self._podar(cola, ahora)
            cola.append(
                EpisodioSesion(
                    instante=ahora,
                    condicion_luz=condicion_luz,
                    desenfoque=desenfoque,
                    herramienta_exitosa=herramienta_exitosa,
                )
            )

    def resumen(self) -> dict:
        ahora = time.monotonic()
        with self._candado:
            activas = 0
            episodios_totales = 0
            ultimo_regimen = None
            for clave, cola in list(self._sesiones.items()):
                self._podar(cola, ahora)
                if cola:
                    activas += 1
                    episodios_totales += len(cola)
                    if clave.startswith("sesion:"):
                        luces = Counter(e.condicion_luz for e in cola)
                        ultimo_regimen = luces.most_common(1)[0][0]
            return {
                "sesiones_activas": activas,
                "episodios_corto_plazo": episodios_totales,
                "regimen_reciente": ultimo_regimen,
            }


class MemoriaLargoPlazo:
    """Calibración empírica alimentada por los dictámenes humanos registrados en PostgreSQL."""

    def __init__(self) -> None:
        self._candado = threading.Lock()
        self._revisados = 0
        self._aciertos = 0
        self._corregidos = 0
        self._por_luz: dict[str, tuple[int, int]] = {}  # condicion_luz -> (aciertos, total)
        self._actualizado_en: float = 0.0

    def actualizar_desde_backend(self, datos: dict) -> None:
        with self._candado:
            self._revisados = max(0, int(datos.get("revisados") or 0))
            self._aciertos = max(0, int(datos.get("aciertos") or 0))
            self._corregidos = max(0, int(datos.get("corregidos") or 0))
            por_luz_raw = datos.get("por_condicion_luz") or {}
            limpio: dict[str, tuple[int, int]] = {}
            if isinstance(por_luz_raw, dict):
                for k, v in por_luz_raw.items():
                    if isinstance(v, dict):
                        limpio[str(k)] = (int(v.get("aciertos") or 0), int(v.get("revisados") or 0))
            self._por_luz = limpio
            self._actualizado_en = time.monotonic()

    def necesita_sincronizar(self, intervalo_s: float = 30.0) -> bool:
        with self._candado:
            return self._actualizado_en == 0.0 or (time.monotonic() - self._actualizado_en) >= intervalo_s

    def calibrar_confianza(self, confianza_bruta: float, condicion_luz: str) -> tuple[float, float]:
        """Devuelve `(confianza_calibrada, fiabilidad_empirica)` usando suavizado Bayesiano."""
        with self._candado:
            aciertos_luz, total_luz = self._por_luz.get(condicion_luz, (0, 0))
            if total_luz >= 3:
                fiabilidad = (aciertos_luz + PRIOR_ACIERTOS) / (total_luz + PRIOR_TOTAL)
            else:
                fiabilidad = (self._aciertos + PRIOR_ACIERTOS) / (self._revisados + PRIOR_TOTAL)

        prior_base = PRIOR_ACIERTOS / PRIOR_TOTAL
        factor = fiabilidad / prior_base
        calibrada = 0.72 * confianza_bruta + 0.28 * (confianza_bruta * factor)
        calibrada = max(0.05, min(0.995, calibrada))
        return round(calibrada, 3), round(fiabilidad, 3)

    def resumen(self) -> dict:
        with self._candado:
            precision = round(self._aciertos / self._revisados, 3) if self._revisados > 0 else None
            fiabilidad = round((self._aciertos + PRIOR_ACIERTOS) / (self._revisados + PRIOR_TOTAL), 3)
            return {
                "revisados": self._revisados,
                "aciertos": self._aciertos,
                "corregidos": self._corregidos,
                "precision_empirica": precision,
                "factor_calibracion": fiabilidad,
            }
