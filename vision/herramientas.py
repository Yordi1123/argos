"""Sensores internos de escena y repertorio de actuadores perceptuales (OpenCV/NumPy).

Todas las operaciones trabajan exclusivamente en memoria RAM sobre copias de matrices BGR,
preservando intacta la evidencia original en disco y su huella SHA-256.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import cv2
import numpy as np


@dataclass
class PerfilEscena:
    ancho_px: int
    alto_px: int
    luminancia: float
    contraste: float
    nitidez: float
    fraccion_oscura: float
    fraccion_saturada: float
    condicion_luz: str   # DIURNA | BAJA_LUZ | NOCTURNA | CONTRALUZ | SOBREEXPUESTA
    desenfoque: str      # BAJO | MODERADO | ALTO

    def a_diccionario(self) -> dict:
        return asdict(self)


def diagnosticar_escena(img_bgr: np.ndarray) -> PerfilEscena:
    """Sensor interno de escena: evalúa iluminación, rango dinámico y enfoque."""
    alto, ancho = img_bgr.shape[:2]
    gris = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    if ancho > 720:
        escala = 640.0 / float(ancho)
        gris_muestra = cv2.resize(
            gris,
            (640, max(1, round(alto * escala))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        gris_muestra = gris

    luminancia = float(np.mean(gris_muestra))
    p5, p95 = np.percentile(gris_muestra, [5, 95])
    contraste = float(p95 - p5)
    fraccion_oscura = float(np.mean(gris_muestra < 42))
    fraccion_saturada = float(np.mean(gris_muestra > 235))
    nitidez = float(cv2.Laplacian(gris_muestra, cv2.CV_64F).var())

    if luminancia < 52.0:
        condicion_luz = "NOCTURNA"
    elif (fraccion_oscura > 0.24 and fraccion_saturada > 0.07) or (contraste > 188.0 and fraccion_oscura > 0.20):
        condicion_luz = "CONTRALUZ"
    elif luminancia < 88.0:
        condicion_luz = "BAJA_LUZ"
    elif luminancia > 198.0 or fraccion_saturada > 0.35:
        condicion_luz = "SOBREEXPUESTA"
    else:
        condicion_luz = "DIURNA"

    if nitidez < 55.0:
        desenfoque = "ALTO"
    elif nitidez < 130.0:
        desenfoque = "MODERADO"
    else:
        desenfoque = "BAJO"

    return PerfilEscena(
        ancho_px=ancho,
        alto_px=alto,
        luminancia=round(luminancia, 1),
        contraste=round(contraste, 1),
        nitidez=round(nitidez, 1),
        fraccion_oscura=round(fraccion_oscura, 3),
        fraccion_saturada=round(fraccion_saturada, 3),
        condicion_luz=condicion_luz,
        desenfoque=desenfoque,
    )


def corregir_baja_luz(img_bgr: np.ndarray) -> np.ndarray:
    """Actuador fotométrico: corrección Gamma adaptativa + CLAHE suave para capturas oscuras."""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    canal_l, canal_a, canal_b = cv2.split(lab)
    media_l = max(8.0, float(np.mean(canal_l)))
    gamma = math.log(122.0 / 255.0) / math.log(media_l / 255.0)
    gamma = max(0.38, min(0.85, gamma))
    tabla = np.array([min(255, round(((i / 255.0) ** gamma) * 255.0)) for i in range(256)], dtype=np.uint8)
    l_gamma = cv2.LUT(canal_l, tabla)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(6, 6))
    l_eq = clahe.apply(l_gamma)
    return cv2.cvtColor(cv2.merge((l_eq, canal_a, canal_b)), cv2.COLOR_LAB2BGR)


def compensar_contraluz(img_bgr: np.ndarray) -> np.ndarray:
    """Actuador fotométrico: comprime altas luces y levanta sombras en contraluz o sobreexposición."""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    canal_l, canal_a, canal_b = cv2.split(lab)
    norm = canal_l.astype(np.float32) / 255.0
    # Levanta sombras y modera saturación extrema antes del contraste adaptativo local
    balance = np.clip(np.sqrt(norm) * 0.65 + norm * 0.35, 0.0, 1.0)
    l_bal = (balance * 255.0).astype(np.uint8)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    return cv2.cvtColor(cv2.merge((clahe.apply(l_bal), canal_a, canal_b)), cv2.COLOR_LAB2BGR)


def realzar_nitidez(roi_bgr: np.ndarray) -> np.ndarray:
    """Actuador de restauración ligera: filtrado bilateral + máscara de enfoque (unsharp)."""
    suavizada = cv2.bilateralFilter(roi_bgr, d=5, sigmaColor=35, sigmaSpace=35)
    difusa = cv2.GaussianBlur(suavizada, (0, 0), sigmaX=1.35)
    return cv2.addWeighted(suavizada, 1.65, difusa, -0.65, 0)


def estimar_inclinacion_grados(roi_bgr: np.ndarray) -> float:
    """Estima la inclinación horizontal de la banda de caracteres en [-45, 45] grados."""
    alto, ancho = roi_bgr.shape[:2]
    if alto < 16 or ancho < 32:
        return 0.0
    gris = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
    grad_x = cv2.Sobel(gris, cv2.CV_16S, 1, 0, ksize=3)
    abs_x = cv2.convertScaleAbs(grad_x)
    _, binaria = cv2.threshold(abs_x, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    nucleo = cv2.getStructuringElement(cv2.MORPH_RECT, (max(5, ancho // 10), 3))
    cerrada = cv2.morphologyEx(binaria, cv2.MORPH_CLOSE, nucleo)
    contornos, _ = cv2.findContours(cerrada, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contornos:
        return 0.0

    area_min = (alto * ancho) * 0.08
    candidatos = [c for c in contornos if cv2.contourArea(c) >= area_min]
    if not candidatos:
        return 0.0

    mayor = max(candidatos, key=cv2.contourArea)
    (_, _), (rw, rh), angulo = cv2.minAreaRect(mayor)
    if rw < rh:
        angulo += 90.0
    if angulo > 45.0:
        angulo -= 90.0
    elif angulo < -45.0:
        angulo += 90.0
    return round(float(angulo), 2)


def rectificar_inclinacion(roi_bgr: np.ndarray) -> tuple[np.ndarray, float]:
    """Actuador geométrico: endereza placas inclinadas entre 2.5° y 24°."""
    angulo = estimar_inclinacion_grados(roi_bgr)
    if abs(angulo) < 2.5 or abs(angulo) > 24.0:
        return roi_bgr, 0.0
    alto, ancho = roi_bgr.shape[:2]
    centro = (ancho / 2.0, alto / 2.0)
    matriz = cv2.getRotationMatrix2D(centro, angulo, 1.0)
    enderezada = cv2.warpAffine(
        roi_bgr,
        matriz,
        (ancho, alto),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return enderezada, angulo


def preparar_recorte_ocr(
    recorte_bgr: np.ndarray,
    *,
    mejorar_contraste: bool = False,
    enfocar: bool = False,
    enderezar: bool = False,
) -> tuple[np.ndarray, list[str]]:
    """Prepara la región de la placa para RapidOCR encadenando los actuadores solicitados."""
    img = recorte_bgr
    operaciones: list[str] = []

    alto, ancho = img.shape[:2]
    if 0 < alto < 104 and ancho > 0:
        escala = 116.0 / float(alto)
        img = cv2.resize(img, (max(1, round(ancho * escala)), 116), interpolation=cv2.INTER_CUBIC)
        operaciones.append("ampliar_roi")

    if enderezar:
        img, angulo = rectificar_inclinacion(img)
        if abs(angulo) >= 2.5:
            operaciones.append(f"enderezar({angulo:+.1f}°)")

    if mejorar_contraste:
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        canal_l, canal_a, canal_b = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(4, 4))
        img = cv2.cvtColor(cv2.merge((clahe.apply(canal_l), canal_a, canal_b)), cv2.COLOR_LAB2BGR)
        operaciones.append("clahe")

    if enfocar:
        img = realzar_nitidez(img)
        operaciones.append("realzar_nitidez")

    con_borde = cv2.copyMakeBorder(img, 8, 8, 8, 8, cv2.BORDER_REPLICATE)
    return con_borde, operaciones
