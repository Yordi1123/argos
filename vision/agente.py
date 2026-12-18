"""Núcleo deliberativo del Agente Inteligente de Visión Vial (ARGOS).

Arquitectura Basada en Modelo y Utilidad con Supervisión Humana (PEAS / MAPE-K):
  1. Monitor de escena: perfila iluminación, contraluz y nitidez de la evidencia.
  2. Planificador + Memoria Corto Plazo: selecciona qué herramientas ejecutar según el entorno.
  3. Bucle deliberativo acotado (`MAX_PASOS = 4`): observa el resultado de cada acción y replanifica
     (p. ej. si YOLOv11s ya localizó la placa pero falló el OCR, restaura el recorte en vez de repetir YOLO).
  4. Módulo Crítico (Autocrítica) + Memoria Largo Plazo: detecta ambigüedad multi-vehículo,
     verifica consenso entre lecturas y calibra la confianza con la precisión validada por humanos.
"""
from __future__ import annotations

import base64
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import cv2
import numpy as np

try:
    from .herramientas import (
        PerfilEscena,
        compensar_contraluz,
        corregir_baja_luz,
        diagnosticar_escena,
        preparar_recorte_ocr,
    )
    from .memoria import MemoriaCortoPlazo, MemoriaLargoPlazo
except ImportError:
    from herramientas import (  # type: ignore[no-redef]
        PerfilEscena,
        compensar_contraluz,
        corregir_baja_luz,
        diagnosticar_escena,
        preparar_recorte_ocr,
    )
    from memoria import MemoriaCortoPlazo, MemoriaLargoPlazo  # type: ignore[no-redef]

MODELO_VERSION_DEFECTO = "argos-agente-v1(yolov11s+ocr)"
IMGSZ_DEFECTO = 800
IMGSZ_MULTIESCALA = 1120
UMBRAL_CONF_DEFECTO = 0.25
MAX_PASOS = 4
MAX_FOTOS_EVALUAR = 5
MAX_PASOS_MULTIFOTO = 6

FORMATO_PLACA_SIIV = re.compile(r"^[A-Z0-9]{3}-\d{3}$")
FORMATO_CANDIDATO_PARCIAL = re.compile(r"^[A-Z0-9]{2,3}-[A-Z0-9]{2,3}$")
IMGSZ_OCR_ESCENA = 1280
ENCABEZADOS_IGNORADOS = {"PERU", "PERÚ", "PE", "DELPERU", "REPUBLICADELPERU"}
MAPA_DIGITO_OCR = str.maketrans({
    "O": "0",
    "Q": "0",
    "D": "0",
    "I": "1",
    "L": "1",
    "Z": "2",
    "S": "5",
    "G": "6",
    "B": "8",
})


@dataclass
class CajaPlaca:
    x1: int
    y1: int
    x2: int
    y2: int
    ancho_img: int
    alto_img: int


@dataclass
class PasoAgente:
    paso: int
    observacion: str
    herramienta: str
    resultado: str
    confianza: float | None = None
    ms: float = 0.0


@dataclass
class ResultadoDeteccion:
    detectada: bool
    placa_candidata: str | None = None
    texto_ocr: str | None = None
    confianza: float | None = None
    confianza_deteccion: float | None = None
    confianza_ocr: float | None = None
    caja: CajaPlaca | None = None
    recorte_base64: str | None = None
    tiempo_ms: float = 0.0
    modelo_version: str = MODELO_VERSION_DEFECTO
    error: str | None = None
    diagnostico: str = "SIN_PLACA"
    escena: dict = field(default_factory=dict)
    pasos: list[PasoAgente] = field(default_factory=list)
    ambiguo: bool = False
    irrecuperable: bool = False

    def a_diccionario(self) -> dict:
        d = asdict(self)
        if self.caja is None:
            d["caja"] = None
        return d


@dataclass
class _HipotesisCaja:
    caja: CajaPlaca
    recorte_bgr: np.ndarray
    conf_yolo: float
    placa: str | None
    texto_crudo: str | None
    conf_ocr: float
    formato_valido: bool
    herramienta: str


def _limpiar_fragmento(texto: str) -> str:
    limpio = re.sub(r"[^A-Z0-9]", "", texto.upper())
    if limpio in ENCABEZADOS_IGNORADOS:
        return ""
    if limpio.startswith("PERU") and len(limpio) >= 9:
        limpio = limpio[4:]
    return limpio


def normalizar_placa_peru(lineas: list[tuple[str, float]]) -> tuple[str | None, str | None, float]:
    """Recibe pares (texto, confianza) del OCR y devuelve (placa_normalizada, texto_crudo, confianza_ocr)."""
    if not lineas:
        return None, None, 0.0

    utiles: list[tuple[str, float]] = []
    crudos: list[str] = []
    for txt, conf in lineas:
        crudos.append(txt.strip())
        limpio = _limpiar_fragmento(txt)
        if limpio:
            utiles.append((limpio, float(conf)))

    texto_crudo = " ".join(crudos).strip() or None
    if not utiles:
        return None, texto_crudo, 0.0

    candidatos: list[tuple[str, float]] = list(utiles)
    if len(utiles) > 1:
        unido = "".join(t for t, _ in utiles)
        conf_media = sum(c for _, c in utiles) / len(utiles)
        candidatos.append((unido, conf_media))

    for cand, conf in candidatos:
        for inicio in range(0, max(1, len(cand) - 5)):
            sub = cand[inicio:inicio + 6]
            if len(sub) != 6:
                continue
            prefijo = sub[:3]
            sufijo = sub[3:].translate(MAPA_DIGITO_OCR)
            formateada = f"{prefijo}-{sufijo}"
            if FORMATO_PLACA_SIIV.match(formateada):
                return formateada, texto_crudo, conf

    mejor_txt, mejor_conf = max(candidatos, key=lambda x: (4 <= len(x[0]) <= 8, x[1]))
    if len(mejor_txt) < 4:
        return None, texto_crudo, 0.0
    if len(mejor_txt) == 6:
        return f"{mejor_txt[:3]}-{mejor_txt[3:]}", texto_crudo, mejor_conf
    if len(mejor_txt) == 5 and any("-" in c for c in crudos):
        return f"{mejor_txt[:3]}-{mejor_txt[3:]}", texto_crudo, mejor_conf
    return mejor_txt[:10], texto_crudo, mejor_conf


def _codificar_png_base64(img_bgr: np.ndarray) -> str | None:
    ok, buf = cv2.imencode(".png", img_bgr)
    if not ok:
        return None
    return "data:image/png;base64," + base64.b64encode(buf.tobytes()).decode("ascii")


def _iou(a: CajaPlaca, b: CajaPlaca) -> float:
    ix1, iy1 = max(a.x1, b.x1), max(a.y1, b.y1)
    ix2, iy2 = min(a.x2, b.x2), min(a.y2, b.y2)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter <= 0:
        return 0.0
    area_a = max(1, (a.x2 - a.x1) * (a.y2 - a.y1))
    area_b = max(1, (b.x2 - b.x1) * (b.y2 - b.y1))
    return inter / float(area_a + area_b - inter)


class AgenteVisionVial:
    """Agente deliberativo basado en modelo y utilidad sobre YOLOv11s + RapidOCR."""

    def __init__(
        self,
        ruta_modelo: Path,
        imgsz: int = IMGSZ_DEFECTO,
        umbral_conf: float = UMBRAL_CONF_DEFECTO,
        dispositivo: str = "cpu",
        modelo_version: str = MODELO_VERSION_DEFECTO,
        memoria_corto: MemoriaCortoPlazo | None = None,
        memoria_largo: MemoriaLargoPlazo | None = None,
    ) -> None:
        from rapidocr_onnxruntime import RapidOCR
        from ultralytics import YOLO

        if not ruta_modelo.is_file():
            raise FileNotFoundError(f"No se encontró el modelo YOLOv11s en {ruta_modelo}")

        self.ruta_modelo = ruta_modelo
        self.imgsz = imgsz
        self.umbral_conf = umbral_conf
        self.dispositivo = dispositivo
        self.modelo_version = modelo_version
        self.memoria_corto = memoria_corto or MemoriaCortoPlazo()
        self.memoria_largo = memoria_largo or MemoriaLargoPlazo()
        self._candado = threading.Lock()
        self._yolo = YOLO(str(ruta_modelo))
        self._ocr = RapidOCR()

    # ------------------------------------------------------------------ primitivas de inferencia

    def _leer_ocr(
        self,
        recorte: np.ndarray,
        *,
        mejorar_contraste: bool = False,
        enfocar: bool = False,
        enderezar: bool = False,
    ) -> tuple[str | None, str | None, float, list[str]]:
        preparada, ops = preparar_recorte_ocr(
            recorte,
            mejorar_contraste=mejorar_contraste,
            enfocar=enfocar,
            enderezar=enderezar,
        )
        salida_ocr, _ = self._ocr(preparada)
        if not salida_ocr:
            return None, None, 0.0, ops
        ordenadas = sorted(
            salida_ocr,
            key=lambda item: (float(item[0][0][1]), float(item[0][0][0])),
        )
        lineas = [(str(item[1]), float(item[2])) for item in ordenadas if item[1]]
        placa, crudo, conf = normalizar_placa_peru(lineas)
        return placa, crudo, conf, ops

    def _detectar_y_leer_cuadro(
        self,
        img_bgr: np.ndarray,
        *,
        imgsz: int,
        umbral: float,
        etiqueta_herramienta: str,
        enfocar_roi: bool = False,
    ) -> list[_HipotesisCaja]:
        alto_img, ancho_img = img_bgr.shape[:2]
        predicciones = self._yolo.predict(
            img_bgr,
            imgsz=imgsz,
            conf=umbral,
            device=self.dispositivo,
            verbose=False,
        )
        cajas = predicciones[0].boxes if predicciones else None
        if cajas is None or len(cajas) == 0:
            return []

        indices = sorted(range(len(cajas)), key=lambda i: float(cajas.conf[i].item()), reverse=True)[:3]
        hipotesis: list[_HipotesisCaja] = []
        for idx in indices:
            conf_yolo = float(cajas.conf[idx].item())
            rx1, ry1, rx2, ry2 = cajas.xyxy[idx].tolist()
            x1 = max(0, min(ancho_img - 1, int(round(rx1))))
            y1 = max(0, min(alto_img - 1, int(round(ry1))))
            x2 = max(x1 + 1, min(ancho_img, int(round(rx2))))
            y2 = max(y1 + 1, min(alto_img, int(round(ry2))))

            pad_x = max(2, int((x2 - x1) * 0.06))
            pad_y = max(2, int((y2 - y1) * 0.10))
            cx1, cy1 = max(0, x1 - pad_x), max(0, y1 - pad_y)
            cx2, cy2 = min(ancho_img, x2 + pad_x), min(alto_img, y2 + pad_y)
            recorte = img_bgr[cy1:cy2, cx1:cx2]

            placa, crudo, conf_ocr, _ = self._leer_ocr(recorte, enfocar=enfocar_roi)
            es_valida = bool(placa and FORMATO_PLACA_SIIV.match(placa))
            if not es_valida:
                # Respaldo rápido con CLAHE sobre la misma caja
                placa_c, crudo_c, conf_c, _ = self._leer_ocr(recorte, mejorar_contraste=True, enfocar=enfocar_roi)
                if placa_c and FORMATO_PLACA_SIIV.match(placa_c):
                    placa, crudo, conf_ocr, es_valida = placa_c, crudo_c, conf_c, True
                elif placa is None and placa_c is not None:
                    placa, crudo, conf_ocr = placa_c, crudo_c, conf_c
                elif crudo is None:
                    crudo = crudo_c

            hipotesis.append(
                _HipotesisCaja(
                    caja=CajaPlaca(x1=x1, y1=y1, x2=x2, y2=y2, ancho_img=ancho_img, alto_img=alto_img),
                    recorte_bgr=recorte,
                    conf_yolo=conf_yolo,
                    placa=placa,
                    texto_crudo=crudo,
                    conf_ocr=conf_ocr,
                    formato_valido=es_valida,
                    herramienta=etiqueta_herramienta,
                )
            )
        return hipotesis

    def _explorar_ocr_escena(self, img_bgr: np.ndarray) -> list[_HipotesisCaja]:
        """Actuador de respaldo profundo (DBNet + SVTR): localiza placas en escena cuando YOLO devuelve 0 cajas.

        Útil para maquetas a escala, ángulos atípicos o encuadres sin contexto completo de carrocería.
        Filtra estrictamente candidatos con estructura alfanumérica de placa para evitar falsos positivos.
        """
        alto_img, ancho_img = img_bgr.shape[:2]
        escala = min(1.0, IMGSZ_OCR_ESCENA / float(max(ancho_img, alto_img, 1)))
        muestra = (
            cv2.resize(
                img_bgr,
                (max(2, round(ancho_img * escala)), max(2, round(alto_img * escala))),
                interpolation=cv2.INTER_AREA,
            )
            if escala < 1.0
            else img_bgr
        )
        salida_ocr, _ = self._ocr(muestra)
        if not salida_ocr:
            return []

        inv = 1.0 / escala
        encabezados: list[tuple[int, int, int, int]] = []
        candidatos_brutos: list[tuple[tuple[int, int, int, int], str, float]] = []

        for caja_pts, txt_raw, conf_raw in salida_ocr:
            if not txt_raw:
                continue
            xs = [int(round(float(p[0]) * inv)) for p in caja_pts]
            ys = [int(round(float(p[1]) * inv)) for p in caja_pts]
            bx1 = max(0, min(ancho_img - 1, min(xs)))
            by1 = max(0, min(alto_img - 1, min(ys)))
            bx2 = max(bx1 + 1, min(ancho_img, max(xs)))
            by2 = max(by1 + 1, min(alto_img, max(ys)))
            conf = float(conf_raw)
            texto = str(txt_raw).strip().upper()
            alnum = re.sub(r"[^A-Z0-9]", "", texto)

            if alnum in ENCABEZADOS_IGNORADOS:
                encabezados.append((bx1, by1, bx2, by2))
                continue

            tiene_letra = any(ch.isalpha() for ch in alnum)
            tiene_digito = any(ch.isdigit() for ch in alnum)
            if not (tiene_letra and tiene_digito):
                continue
            if not (5 <= len(alnum) <= 7):
                continue
            es_siiv_o_parcial = bool(
                FORMATO_PLACA_SIIV.match(f"{alnum[:3]}-{alnum[3:]}" if len(alnum) == 6 else texto)
                or FORMATO_CANDIDATO_PARCIAL.match(texto)
            )
            umbral_min = 0.45 if len(alnum) == 6 else 0.55
            if not es_siiv_o_parcial or conf < umbral_min:
                continue
            candidatos_brutos.append(((bx1, by1, bx2, by2), texto, conf))

        if not candidatos_brutos:
            return []

        candidatos_brutos.sort(key=lambda item: item[2], reverse=True)
        hipotesis: list[_HipotesisCaja] = []
        for (bx1, by1, bx2, by2), texto, conf_dbnet in candidatos_brutos[:3]:
            bw = max(1, bx2 - bx1)
            bh = max(1, by2 - by1)
            cx_cand = (bx1 + bx2) * 0.5

            # Si existe el encabezado "PERU" inmediatamente encima, ampliar el marco a la placa completa
            tiene_peru = False
            px1, py1, px2, py2 = bx1, by1, bx2, by2
            for ex1, ey1, ex2, ey2 in encabezados:
                cx_enc = (ex1 + ex2) * 0.5
                if abs(cx_enc - cx_cand) <= bw * 1.1 and 0 <= (by1 - ey1) <= bh * 2.2 and ey2 <= by2:
                    tiene_peru = True
                    px1 = min(px1, ex1)
                    py1 = min(py1, ey1)
                    px2 = max(px2, ex2)
                    break

            pad_x = max(6, int((px2 - px1) * 0.16))
            pad_y = max(6, int((py2 - py1) * 0.22))
            cx1, cy1 = max(0, px1 - pad_x), max(0, py1 - pad_y)
            cx2, cy2 = min(ancho_img, px2 + pad_x), min(alto_img, py2 + pad_y)
            recorte = img_bgr[cy1:cy2, cx1:cx2]

            placa_base, crudo_base, conf_base = normalizar_placa_peru([(texto, conf_dbnet)])
            valida_base = bool(placa_base and FORMATO_PLACA_SIIV.match(placa_base))

            # Re-OCR en alta resolución (1080p) sobre el recorte para recuperar posibles caracteres en bordes
            placa, crudo, conf_ocr, es_valida = placa_base, crudo_base, conf_base, valida_base
            if not es_valida:
                p_zoom, c_zoom, cf_zoom, _ = self._leer_ocr(recorte, mejorar_contraste=True, enfocar=True)
                v_zoom = bool(p_zoom and FORMATO_PLACA_SIIV.match(p_zoom))
                if v_zoom or (p_zoom and not placa) or (p_zoom and len(p_zoom) > len(placa or "") and cf_zoom >= 0.55):
                    placa, crudo, conf_ocr, es_valida = p_zoom, c_zoom or crudo, cf_zoom, v_zoom

            if not placa:
                continue

            conf_det = min(0.95, conf_dbnet * (0.94 if tiene_peru else 0.84))
            hipotesis.append(
                _HipotesisCaja(
                    caja=CajaPlaca(x1=px1, y1=py1, x2=px2, y2=py2, ancho_img=ancho_img, alto_img=alto_img),
                    recorte_bgr=recorte,
                    conf_yolo=round(conf_det, 3),
                    placa=placa,
                    texto_crudo=crudo,
                    conf_ocr=round(conf_ocr, 3),
                    formato_valido=es_valida,
                    herramienta="ocr_escena",
                )
            )
        return hipotesis

    def _restaurar_recorte(self, base: _HipotesisCaja) -> tuple[_HipotesisCaja, str]:
        """Actuador fino sobre el ROI ya localizado (enderezar + realzar nitidez + CLAHE) sin repetir YOLO."""
        mejores_ops: list[str] = []
        mejor_placa = base.placa
        mejor_crudo = base.texto_crudo
        mejor_conf = base.conf_ocr
        mejor_valida = base.formato_valido

        for enderezar, enfocar, contraste in (
            (True, True, False),
            (True, True, True),
            (False, True, True),
        ):
            placa, crudo, conf, ops = self._leer_ocr(
                base.recorte_bgr,
                mejorar_contraste=contraste,
                enfocar=enfocar,
                enderezar=enderezar,
            )
            valida = bool(placa and FORMATO_PLACA_SIIV.match(placa))
            if valida and (not mejor_valida or conf > mejor_conf):
                mejor_placa, mejor_crudo, mejor_conf, mejor_valida, mejores_ops = placa, crudo, conf, True, ops
                if conf >= 0.80:
                    break
            elif not mejor_valida and placa and (mejor_placa is None or conf > mejor_conf):
                mejor_placa, mejor_crudo, mejor_conf, mejores_ops = placa, crudo, conf, ops

        etiqueta_ops = "+".join(mejores_ops) if mejores_ops else "enderezar+nitidez"
        return (
            _HipotesisCaja(
                caja=base.caja,
                recorte_bgr=base.recorte_bgr,
                conf_yolo=base.conf_yolo,
                placa=mejor_placa,
                texto_crudo=mejor_crudo,
                conf_ocr=mejor_conf,
                formato_valido=mejor_valida,
                herramienta="restauracion_roi",
            ),
            etiqueta_ops,
        )

    # ------------------------------------------------------------------ planificación + bucle + autocrítica

    def _planificar_cuadro(
        self,
        perfil: PerfilEscena,
        sesion_id: int | str | None,
        intento_cola: int,
        ultimo_diagnostico: str | None,
        exhaustivo: bool,
    ) -> list[tuple[str, str]]:
        """Genera la cola priorizada de herramientas de cuadro completo `(codigo, observacion_motivo)`."""
        ctx = self.memoria_corto.consultar(sesion_id)
        plan: list[tuple[str, str]] = []

        luz_efectiva = perfil.condicion_luz
        nota_memoria = ""
        if luz_efectiva == "DIURNA" and ctx.regimen_luz_dominante in ("NOCTURNA", "BAJA_LUZ"):
            luz_efectiva = ctx.regimen_luz_dominante
            nota_memoria = " (memoria de sesión nocturna)"

        es_reintento_sin_placa = intento_cola >= 2 and (ultimo_diagnostico or "").startswith("SIN_PLACA")

        if es_reintento_sin_placa:
            plan.append((
                "multiescala_1120",
                f"Reintento MAPE-K #{intento_cola} tras {ultimo_diagnostico}: escala ampliada a {IMGSZ_MULTIESCALA} px",
            ))

        if luz_efectiva == "NOCTURNA":
            plan.append((
                "recuperacion_baja_luz",
                f"Escena nocturna (lum. {perfil.luminancia}){nota_memoria}",
            ))
            plan.append(("estandar_800", "Verificación base complementaria (800 px)"))
        elif luz_efectiva in ("CONTRALUZ", "SOBREEXPUESTA"):
            plan.append(("estandar_800", f"Evaluación inicial ante {perfil.condicion_luz.lower()} (lum. {perfil.luminancia})"))
            plan.append(("compensacion_contraluz", f"Rango extremo detectado (contraste {perfil.contraste})"))
        elif luz_efectiva == "BAJA_LUZ":
            plan.append(("estandar_800", f"Evaluación inicial en penumbra (lum. {perfil.luminancia}){nota_memoria}"))
            plan.append(("recuperacion_baja_luz", f"Refuerzo fotométrico por baja iluminación (lum. {perfil.luminancia})"))
        else:
            plan.append(("estandar_800", f"Escena diurna ({perfil.luminancia} lum., nitidez {perfil.nitidez})"))

        if ctx.herramienta_preferida and all(p[0] != ctx.herramienta_preferida for p in plan):
            plan.insert(1, (ctx.herramienta_preferida, f"Priorizada por memoria de sesión ({ctx.herramienta_preferida})"))

        if exhaustivo and all(p[0] != "multiescala_1120" for p in plan):
            plan.append(("multiescala_1120", f"Búsqueda de placas lejanas o pequeñas ({IMGSZ_MULTIESCALA} px)"))

        if all(p[0] != "ocr_escena" for p in plan):
            plan.append((
                "ocr_escena",
                "Respaldo profundo DBNet+OCR sobre escena completa ante 0 cajas YOLO",
            ))

        if exhaustivo and all(p[0] != "recuperacion_baja_luz" for p in plan) and perfil.luminancia < 125:
            plan.append(("recuperacion_baja_luz", "Exploración fotométrica de respaldo"))

        return plan

    def _puntaje_hipotesis(self, h: _HipotesisCaja) -> tuple[int, float]:
        if h.formato_valido and h.placa:
            return (3, round(min(1.0, 0.65 * h.conf_yolo + 0.35 * h.conf_ocr), 4))
        if h.placa:
            return (2, round(min(1.0, 0.50 * h.conf_yolo + 0.50 * h.conf_ocr), 4))
        return (1, round(min(1.0, 0.50 * h.conf_yolo), 4))

    @staticmethod
    def _peso_posicion_fotograma(idx_original: int, nombre: str) -> float:
        """Prioriza ligeramente el cuadro elegido (t0) cuando la nitidez entre vecinos es similar."""
        bajo = nombre.lower()
        if "_t0." in bajo or idx_original == 0:
            return 1.12
        if "_m1." in bajo or "_p1." in bajo or idx_original in (1, 2):
            return 1.05
        return 1.00

    @staticmethod
    def _clave_calidad_resultado(res: ResultadoDeteccion) -> tuple[int, int, float]:
        valida = 1 if (res.detectada and res.placa_candidata and FORMATO_PLACA_SIIV.match(res.placa_candidata)) else 0
        detectada = 1 if res.detectada else 0
        return (valida, detectada, float(res.confianza or 0.0))

    def analizar_archivos(
        self,
        rutas: list[Path],
        *,
        incluir_recorte: bool = False,
        sesion_id: int | str | None = None,
        intento_cola: int = 1,
        ultimo_diagnostico: str | None = None,
    ) -> ResultadoDeteccion:
        """Analiza hasta 5 evidencias fotográficas de un evento con triaje rápido por nitidez."""
        if not rutas:
            return ResultadoDeteccion(
                detectada=False,
                modelo_version=self.modelo_version,
                error="Evento sin archivos de evidencia",
                diagnostico="ARCHIVO_CORRUPTO",
                irrecuperable=True,
            )

        inicio_global = time.perf_counter()
        candidatas_ruta = rutas[:MAX_FOTOS_EVALUAR]
        pasos_acumulados: list[PasoAgente] = []

        # Caso de 1 sola foto: flujo directo sin triaje adicional
        if len(candidatas_ruta) == 1:
            ruta = candidatas_ruta[0]
            if not ruta.is_file():
                return ResultadoDeteccion(
                    detectada=False,
                    modelo_version=self.modelo_version,
                    tiempo_ms=round((time.perf_counter() - inicio_global) * 1000, 1),
                    error=f"No existe el archivo de evidencia: {ruta.name}",
                    diagnostico="ARCHIVO_CORRUPTO",
                    pasos=[
                        PasoAgente(
                            paso=1,
                            observacion=f"Verificación de archivo {ruta.name}"[:295],
                            herramienta="lector_evidencia",
                            resultado="Archivo inexistente en almacenamiento",
                        )
                    ],
                    irrecuperable=True,
                )
            return self.analizar_bytes(
                ruta.read_bytes(),
                incluir_recorte=incluir_recorte,
                sesion_id=sesion_id,
                intento_cola=intento_cola,
                ultimo_diagnostico=ultimo_diagnostico,
                max_pasos=MAX_PASOS,
            )

        # Caso multi-fotograma (hasta 5 cuadros: t0 ± 2): triaje rápido por nitidez Laplaciana (~25 ms)
        t_triaje = time.perf_counter()
        validas: list[tuple[float, int, Path, bytes, PerfilEscena]] = []
        for idx_orig, ruta in enumerate(candidatas_ruta):
            if not ruta.is_file():
                pasos_acumulados.append(
                    PasoAgente(
                        paso=len(pasos_acumulados) + 1,
                        observacion=f"Verificación de archivo {ruta.name}"[:295],
                        herramienta="lector_evidencia",
                        resultado="Archivo inexistente en almacenamiento",
                    )
                )
                continue
            datos_img = ruta.read_bytes()
            arreglo = np.frombuffer(datos_img, dtype=np.uint8)
            img_bgr = cv2.imdecode(arreglo, cv2.IMREAD_COLOR)
            if img_bgr is None:
                pasos_acumulados.append(
                    PasoAgente(
                        paso=len(pasos_acumulados) + 1,
                        observacion=f"Decodificación de {ruta.name}"[:295],
                        herramienta="decodificador_imagen",
                        resultado="Archivo corrupto o ilegible",
                    )
                )
                continue
            perfil = diagnosticar_escena(img_bgr)
            puntaje = perfil.nitidez * self._peso_posicion_fotograma(idx_orig, ruta.name)
            validas.append((puntaje, idx_orig, ruta, datos_img, perfil))

        if not validas:
            return ResultadoDeteccion(
                detectada=False,
                modelo_version=self.modelo_version,
                tiempo_ms=round((time.perf_counter() - inicio_global) * 1000, 1),
                error=f"Ninguna evidencia legible (primera: {candidatas_ruta[0].name})",
                diagnostico="ARCHIVO_CORRUPTO",
                pasos=pasos_acumulados[:20],
                irrecuperable=True,
            )

        validas.sort(key=lambda item: item[0], reverse=True)
        ms_triaje = round((time.perf_counter() - t_triaje) * 1000, 1)
        resumen_orden = ", ".join(
            f"#{idx_o + 1} (nit. {perf.nitidez})" for _, idx_o, _, _, perf in validas
        )
        pasos_acumulados.append(
            PasoAgente(
                paso=len(pasos_acumulados) + 1,
                observacion=f"Triaje por nitidez de {len(validas)}/{len(candidatas_ruta)} fotogramas del evento",
                herramienta=f"triaje_nitidez({len(validas)}_fotos)",
                resultado=f"Orden priorizado: {resumen_orden}"[:295],
                ms=ms_triaje,
            )
        )

        mejor_global: ResultadoDeteccion | None = None
        mejor_idx_orig = validas[0][1]
        mejor_nombre = validas[0][2].name
        pasos_inferencia = 0
        evaluadas = 0

        for pos_ranking, (_, idx_orig, ruta, datos_img, perfil) in enumerate(validas):
            restantes = MAX_PASOS_MULTIFOTO - pasos_inferencia
            if restantes <= 0:
                break
            presupuesto = min(3 if pos_ranking == 0 else 2, restantes)
            evaluadas += 1

            res = self.analizar_bytes(
                datos_img,
                incluir_recorte=incluir_recorte,
                sesion_id=sesion_id,
                intento_cola=intento_cola,
                ultimo_diagnostico=ultimo_diagnostico,
                max_pasos=presupuesto,
                etiqueta_fuente=f"Foto #{idx_orig + 1} (nit. {perfil.nitidez})",
            )

            pasos_inferencia += min(presupuesto, max(1, len(res.pasos)))
            for p in res.pasos:
                if len(pasos_acumulados) >= 20:
                    break
                pasos_acumulados.append(
                    PasoAgente(
                        paso=len(pasos_acumulados) + 1,
                        observacion=p.observacion[:295],
                        herramienta=p.herramienta[:115],
                        resultado=p.resultado[:295],
                        confianza=p.confianza,
                        ms=p.ms,
                    )
                )

            if res.ambiguo:
                res.pasos = list(pasos_acumulados)
                res.tiempo_ms = round((time.perf_counter() - inicio_global) * 1000, 1)
                res.escena.update({
                    "fotogramas_totales": len(validas),
                    "fotogramas_evaluados": evaluadas,
                    "fotograma_seleccionado": f"#{idx_orig + 1} ({ruta.name})",
                })
                return res

            if mejor_global is None or self._clave_calidad_resultado(res) > self._clave_calidad_resultado(mejor_global):
                mejor_global = res
                mejor_idx_orig = idx_orig
                mejor_nombre = ruta.name

            es_siiv = bool(res.detectada and res.placa_candidata and FORMATO_PLACA_SIIV.match(res.placa_candidata))
            # Corte temprano: lectura SIIV confiable en el cuadro más nítido, o lectura sólida tras evaluar ≥2 cuadros
            if es_siiv and ((res.confianza or 0.0) >= 0.72 or evaluadas >= 2):
                break
            if res.detectada and res.placa_candidata and (res.confianza or 0.0) >= 0.70 and evaluadas >= 2:
                break

        assert mejor_global is not None
        if mejor_idx_orig > 0 and mejor_global.detectada and mejor_global.placa_candidata:
            if mejor_global.diagnostico == "LECTURA_CONFIABLE":
                mejor_global.diagnostico = "RECUPERADO_FOTO_ALTERNATIVA"
        mejor_global.pasos = list(pasos_acumulados)
        mejor_global.tiempo_ms = round((time.perf_counter() - inicio_global) * 1000, 1)
        mejor_global.escena.update({
            "fotogramas_totales": len(validas),
            "fotogramas_evaluados": evaluadas,
            "fotograma_seleccionado": f"#{mejor_idx_orig + 1} ({mejor_nombre})",
        })
        return mejor_global

    def analizar_archivo(
        self,
        ruta: Path,
        incluir_recorte: bool = False,
        *,
        sesion_id: int | str | None = None,
        intento_cola: int = 1,
        ultimo_diagnostico: str | None = None,
    ) -> ResultadoDeteccion:
        return self.analizar_archivos(
            [ruta],
            incluir_recorte=incluir_recorte,
            sesion_id=sesion_id,
            intento_cola=intento_cola,
            ultimo_diagnostico=ultimo_diagnostico,
        )

    def analizar_bytes(
        self,
        datos: bytes,
        incluir_recorte: bool = False,
        *,
        sesion_id: int | str | None = None,
        intento_cola: int = 1,
        ultimo_diagnostico: str | None = None,
        max_pasos: int = MAX_PASOS,
        etiqueta_fuente: str | None = None,
    ) -> ResultadoDeteccion:
        inicio = time.perf_counter()
        arreglo = np.frombuffer(datos, dtype=np.uint8)
        img_bgr = cv2.imdecode(arreglo, cv2.IMREAD_COLOR)
        if img_bgr is None:
            return ResultadoDeteccion(
                detectada=False,
                modelo_version=self.modelo_version,
                tiempo_ms=round((time.perf_counter() - inicio) * 1000, 1),
                error="No se pudo decodificar la imagen",
                diagnostico="ARCHIVO_CORRUPTO",
                pasos=[
                    PasoAgente(
                        paso=1,
                        observacion="Decodificación inicial de bytes",
                        herramienta="decodificador_imagen",
                        resultado="Formato corrupto o no soportado",
                        ms=round((time.perf_counter() - inicio) * 1000, 1),
                    )
                ],
                irrecuperable=True,
            )

        perfil = diagnosticar_escena(img_bgr)
        # En prueba interactiva (incluir_recorte=True) o en reintento >=2 habilitamos plan exhaustivo (incluye 1120 px)
        exhaustivo = incluir_recorte or intento_cola >= 2
        cola_plan = self._planificar_cuadro(perfil, sesion_id, intento_cola, ultimo_diagnostico, exhaustivo)

        pasos: list[PasoAgente] = []
        todas_hipotesis: list[_HipotesisCaja] = []
        ejecuto_multiescala = False
        restauro_roi = False

        with self._candado:
            idx_plan = 0
            while len(pasos) < max_pasos and idx_plan < len(cola_plan):
                codigo, motivo = cola_plan[idx_plan]
                idx_plan += 1
                # El respaldo de escena completa solo corre si las pasadas YOLO anteriores no hallaron ninguna caja
                if codigo == "ocr_escena" and todas_hipotesis:
                    continue
                if etiqueta_fuente and len(pasos) == 0:
                    motivo = f"{etiqueta_fuente} · {motivo}"

                t_paso = time.perf_counter()
                enfocar_inicial = perfil.desenfoque == "ALTO"

                if codigo == "ocr_escena":
                    hipotesis = self._explorar_ocr_escena(img_bgr)
                    nombre_h = f"exploracion_ocr_escena(dbnet+{IMGSZ_OCR_ESCENA}px)"
                elif codigo == "recuperacion_baja_luz":
                    procesada = corregir_baja_luz(img_bgr)
                    hipotesis = self._detectar_y_leer_cuadro(
                        procesada,
                        imgsz=self.imgsz,
                        umbral=self.umbral_conf,
                        etiqueta_herramienta=codigo,
                        enfocar_roi=enfocar_inicial,
                    )
                    nombre_h = "recuperacion_baja_luz(gamma+clahe)"
                elif codigo == "compensacion_contraluz":
                    procesada = compensar_contraluz(img_bgr)
                    hipotesis = self._detectar_y_leer_cuadro(
                        procesada,
                        imgsz=self.imgsz,
                        umbral=self.umbral_conf,
                        etiqueta_herramienta=codigo,
                        enfocar_roi=enfocar_inicial,
                    )
                    nombre_h = "compensacion_contraluz(lab+clahe)"
                elif codigo == "multiescala_1120":
                    ejecuto_multiescala = True
                    fuente = corregir_baja_luz(img_bgr) if perfil.condicion_luz in ("NOCTURNA", "BAJA_LUZ") else img_bgr
                    hipotesis = self._detectar_y_leer_cuadro(
                        fuente,
                        imgsz=IMGSZ_MULTIESCALA,
                        umbral=max(0.16, self.umbral_conf - 0.08),
                        etiqueta_herramienta=codigo,
                        enfocar_roi=True,
                    )
                    nombre_h = f"yolo_multiescala({IMGSZ_MULTIESCALA}px)"
                else:
                    hipotesis = self._detectar_y_leer_cuadro(
                        img_bgr,
                        imgsz=self.imgsz,
                        umbral=self.umbral_conf,
                        etiqueta_herramienta="estandar_800",
                        enfocar_roi=enfocar_inicial,
                    )
                    nombre_h = f"yolo_estandar({self.imgsz}px)+ocr"

                ms_paso = round((time.perf_counter() - t_paso) * 1000, 1)
                todas_hipotesis.extend(hipotesis)

                if not hipotesis:
                    pasos.append(
                        PasoAgente(
                            paso=len(pasos) + 1,
                            observacion=motivo,
                            herramienta=nombre_h,
                            resultado="0 placas localizadas",
                            confianza=None,
                            ms=ms_paso,
                        )
                    )
                    continue

                mejor_paso = max(hipotesis, key=self._puntaje_hipotesis)
                _, conf_paso = self._puntaje_hipotesis(mejor_paso)
                resumen_lectura = (
                    f"Placa {mejor_paso.placa} ({'formato SIIV' if mejor_paso.formato_valido else 'lectura parcial'})"
                    if mejor_paso.placa
                    else f"Placa localizada (YOLO {mejor_paso.conf_yolo:.2f}), texto ilegible"
                )
                pasos.append(
                    PasoAgente(
                        paso=len(pasos) + 1,
                        observacion=motivo,
                        herramienta=nombre_h,
                        resultado=resumen_lectura,
                        confianza=round(conf_paso, 3),
                        ms=ms_paso,
                    )
                )

                # Corte temprano: lectura SIIV confiable y sin segunda placa competitiva en el mismo cuadro
                placas_distintas_en_paso = {
                    h.placa for h in hipotesis if h.placa and (h.formato_valido or h.conf_yolo >= 0.45)
                }
                if len(placas_distintas_en_paso) >= 2:
                    break
                if mejor_paso.formato_valido and conf_paso >= 0.78:
                    break
                if mejor_paso.herramienta == "ocr_escena" and mejor_paso.conf_ocr >= 0.80:
                    break

                # Replanificación reactiva: YOLO sí localizó caja, pero OCR falló o dio baja confianza.
                # En vez de repetir YOLO de cuadro completo, restauramos geométrica y ópticamente el ROI.
                if not restauro_roi and len(pasos) < max_pasos and (not mejor_paso.formato_valido or conf_paso < 0.78):
                    restauro_roi = True
                    t_roi = time.perf_counter()
                    restaurada, ops_txt = self._restaurar_recorte(mejor_paso)
                    ms_roi = round((time.perf_counter() - t_roi) * 1000, 1)
                    todas_hipotesis.append(restaurada)
                    _, conf_roi = self._puntaje_hipotesis(restaurada)
                    pasos.append(
                        PasoAgente(
                            paso=len(pasos) + 1,
                            observacion=f"Caja localizada pero lectura insuficiente ({mejor_paso.placa or 'ilegible'})",
                            herramienta=f"restaurar_roi({ops_txt})",
                            resultado=(
                                f"Placa {restaurada.placa} ({'formato SIIV' if restaurada.formato_valido else 'parcial'})"
                                if restaurada.placa
                                else "Continúa ilegible tras restauración"
                            ),
                            confianza=round(conf_roi, 3),
                            ms=ms_roi,
                        )
                    )
                    if restaurada.formato_valido and conf_roi >= 0.72:
                        break

        # ------------------------------------------------------------------ Módulo Crítico (Autocrítica)
        escena_dict = perfil.a_diccionario()
        if not todas_hipotesis:
            self.memoria_corto.registrar(sesion_id, perfil.condicion_luz, perfil.desenfoque, None)
            sufijo = (
                f"_{perfil.condicion_luz}"
                if perfil.condicion_luz in ("NOCTURNA", "CONTRALUZ", "BAJA_LUZ")
                else ("_DESENFOQUE" if perfil.desenfoque == "ALTO" else "")
            )
            diagnostico_fallo = f"SIN_PLACA{sufijo}"
            escena_dict.update({"cajas_detectadas": 0, "ambiguo": False})
            return ResultadoDeteccion(
                detectada=False,
                modelo_version=self.modelo_version,
                tiempo_ms=round((time.perf_counter() - inicio) * 1000, 1),
                error=f"Sin placa localizada ({perfil.condicion_luz.lower()}, nitidez {perfil.nitidez})",
                diagnostico=diagnostico_fallo,
                escena=escena_dict,
                pasos=pasos,
                ambiguo=False,
                irrecuperable=ejecuto_multiescala,
            )

        # Agrupar cajas espacialmente distintas (IoU < 0.30) para detectar múltiples vehículos en escena
        grupos_espaciales: list[list[_HipotesisCaja]] = []
        for h in todas_hipotesis:
            asignado = False
            for g in grupos_espaciales:
                if _iou(h.caja, g[0].caja) >= 0.30:
                    g.append(h)
                    asignado = True
                    break
            if not asignado:
                grupos_espaciales.append([h])

        mejores_por_vehiculo = [max(g, key=self._puntaje_hipotesis) for g in grupos_espaciales]
        placas_competitivas = [
            m for m in mejores_por_vehiculo
            if (m.formato_valido or (m.placa and m.conf_yolo >= 0.45))
        ]
        placas_unicas = sorted({m.placa for m in placas_competitivas if m.placa})

        elegida = max(todas_hipotesis, key=self._puntaje_hipotesis)
        _, confianza_bruta = self._puntaje_hipotesis(elegida)

        # Autocrítica 1: ¿Existen múltiples placas de distintos vehículos en el mismo cuadro?
        if len(placas_unicas) >= 2:
            lista_placas = ", ".join(placas_unicas[:3])
            pasos.append(
                PasoAgente(
                    paso=len(pasos) + 1,
                    observacion=f"Detección de {len(grupos_espaciales)} regiones vehiculares independientes",
                    herramienta="autocritica_escena",
                    resultado=f"Ambigüedad: múltiples placas legibles ({lista_placas})",
                    confianza=round(confianza_bruta * 0.5, 3),
                    ms=0.1,
                )
            )
            escena_dict.update({
                "cajas_detectadas": len(grupos_espaciales),
                "ambiguo": True,
                "placas_en_conflicto": placas_unicas,
            })
            return ResultadoDeteccion(
                detectada=True,
                placa_candidata=elegida.placa,
                texto_ocr=elegida.texto_crudo,
                confianza=round(confianza_bruta * 0.5, 3),
                confianza_deteccion=round(elegida.conf_yolo, 3),
                confianza_ocr=round(elegida.conf_ocr, 3) if elegida.placa else None,
                caja=elegida.caja,
                recorte_base64=_codificar_png_base64(elegida.recorte_bgr) if incluir_recorte else None,
                tiempo_ms=round((time.perf_counter() - inicio) * 1000, 1),
                modelo_version=self.modelo_version,
                error=f"Ambigüedad en escena: múltiples placas detectadas ({lista_placas})",
                diagnostico="AMBIGUEDAD_MULTIPLES_PLACAS",
                escena=escena_dict,
                pasos=pasos,
                ambiguo=True,
                irrecuperable=True,
            )

        # Autocrítica 2: Consenso o discrepancia de caracteres sobre el mismo vehículo entre pasos
        grupo_principal = next(g for g in grupos_espaciales if elegida in g)
        lecturas_siiv_mismo = {h.placa for h in grupo_principal if h.formato_valido and h.placa}
        if len(lecturas_siiv_mismo) >= 2:
            confianza_bruta *= 0.86
            nota_critica = f"Discrepancia entre herramientas ({' vs '.join(sorted(lecturas_siiv_mismo))}); confianza moderada"
        elif sum(1 for h in grupo_principal if h.placa == elegida.placa and h.formato_valido) >= 2:
            confianza_bruta = min(0.99, confianza_bruta + 0.025)
            nota_critica = f"Consenso entre pasadas para {elegida.placa}"
        else:
            nota_critica = None

        # Autocrítica 3: Calibración con Memoria de Largo Plazo (dictámenes humanos históricos)
        confianza_calibrada, fiabilidad_empirica = self.memoria_largo.calibrar_confianza(
            confianza_bruta, perfil.condicion_luz
        )
        if nota_critica:
            pasos.append(
                PasoAgente(
                    paso=len(pasos) + 1,
                    observacion="Verificación cruzada y calibración empírica",
                    herramienta="autocritica_consenso",
                    resultado=nota_critica,
                    confianza=confianza_calibrada,
                    ms=0.1,
                )
            )

        # Clasificación explicable del diagnóstico final
        if not elegida.placa:
            diagnostico = "PLACA_ILEGIBLE"
            ganadora = None
        elif elegida.herramienta == "ocr_escena":
            diagnostico = "RECUPERADO_OCR_ESCENA"
            ganadora = None
        elif not elegida.formato_valido:
            diagnostico = "LECTURA_PARCIAL"
            ganadora = None
        elif elegida.herramienta == "recuperacion_baja_luz":
            diagnostico = "RECUPERADO_BAJA_LUZ"
            ganadora = elegida.herramienta
        elif elegida.herramienta == "compensacion_contraluz":
            diagnostico = "RECUPERADO_CONTRALUZ"
            ganadora = elegida.herramienta
        elif elegida.herramienta == "restauracion_roi":
            diagnostico = "RECUPERADO_RESTAURACION_ROI"
            ganadora = "recuperacion_baja_luz" if perfil.condicion_luz in ("NOCTURNA", "BAJA_LUZ") else None
        elif elegida.herramienta == "multiescala_1120":
            diagnostico = "RECUPERADO_MULTIESCALA"
            ganadora = elegida.herramienta
        else:
            diagnostico = "LECTURA_CONFIABLE"
            ganadora = "estandar_800"

        self.memoria_corto.registrar(sesion_id, perfil.condicion_luz, perfil.desenfoque, ganadora)
        escena_dict.update({
            "cajas_detectadas": len(grupos_espaciales),
            "ambiguo": False,
            "fiabilidad_empirica": fiabilidad_empirica,
        })

        return ResultadoDeteccion(
            detectada=True,
            placa_candidata=elegida.placa,
            texto_ocr=elegida.texto_crudo,
            confianza=confianza_calibrada,
            confianza_deteccion=round(elegida.conf_yolo, 3),
            confianza_ocr=round(elegida.conf_ocr, 3) if elegida.placa else None,
            caja=elegida.caja,
            recorte_base64=_codificar_png_base64(elegida.recorte_bgr) if incluir_recorte else None,
            tiempo_ms=round((time.perf_counter() - inicio) * 1000, 1),
            modelo_version=self.modelo_version,
            error=None,
            diagnostico=diagnostico,
            escena=escena_dict,
            pasos=pasos,
            ambiguo=False,
            irrecuperable=False,
        )
