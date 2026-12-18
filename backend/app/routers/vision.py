import json
import urllib.error
import urllib.request

from fastapi import APIRouter, Depends, HTTPException

from ..auth import ADMIN, ROLES_PERSONAS, VISION, Actor, requiere
from ..config import config
from ..db import pool
from ..esquemas import PruebaVisionEntrada

router = APIRouter(prefix="/api/vision", tags=["vision"])


def _consultar_memoria_bd() -> dict:
    """Calcula la precisión empírica del agente frente a los dictámenes humanos registrados."""
    with pool.connection() as conn:
        filas = conn.execute(
            """SELECT COALESCE(a.escena->>'condicion_luz', 'DIURNA') AS luz,
                      COUNT(*) AS revisados,
                      COUNT(*) FILTER (
                          WHERE r.decision = 'CONFIRMAR'
                            AND COALESCE(r.placa_final, a.placa_candidata) = a.placa_candidata
                      ) AS aciertos
               FROM (
                   SELECT DISTINCT ON (evento_id) evento_id, decision, placa_final
                   FROM revisiones
                   WHERE decision IN ('CONFIRMAR', 'DESCARTAR')
                   ORDER BY evento_id, id DESC
               ) r
               JOIN LATERAL (
                   SELECT placa_candidata, escena
                   FROM analisis
                   WHERE evento_id = r.evento_id
                     AND placa_candidata IS NOT NULL
                     AND COALESCE(modelo_version, '') NOT LIKE 'simulador%%'
                   ORDER BY (error IS NULL) DESC, intento DESC LIMIT 1
               ) a ON TRUE
               GROUP BY 1"""
        ).fetchall()

    revisados = sum(int(f["revisados"]) for f in filas)
    aciertos = sum(int(f["aciertos"]) for f in filas)
    por_luz = {
        str(f["luz"]): {"revisados": int(f["revisados"]), "aciertos": int(f["aciertos"])}
        for f in filas
    }
    return {
        "revisados": revisados,
        "aciertos": aciertos,
        "corregidos": max(0, revisados - aciertos),
        "precision_empirica": round(aciertos / revisados, 3) if revisados > 0 else None,
        "por_condicion_luz": por_luz,
    }


@router.get("/memoria")
def memoria_vision(_: Actor = Depends(requiere(VISION, ADMIN))):
    """Memoria de largo plazo para autocalibración del agente de visión."""
    return _consultar_memoria_bd()


@router.get("/estado")
def estado_vision(_: Actor = Depends(requiere(*ROLES_PERSONAS, tipo="usuario"))):
    """Consulta el estado del Agente de Visión, su memoria y el tamaño de la cola pendiente."""
    with pool.connection() as conn:
        cola = conn.execute(
            "SELECT COUNT(*) AS n FROM eventos WHERE estado = 'EN_COLA'"
        ).fetchone()["n"]
    memoria_bd = _consultar_memoria_bd()

    url = f"{config.vision_url.rstrip('/')}/salud"
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            remoto = json.loads(r.read().decode("utf-8"))
    except Exception:
        return {
            "disponible": False,
            "estado": "desconectado",
            "modelo_version": None,
            "dispositivo": None,
            "imgsz": None,
            "procesados": 0,
            "ultimo_evento_en": None,
            "cola_pendiente": cola,
            "memoria": memoria_bd,
            "memoria_corto": None,
            "error": "El servicio de visión no responde",
        }

    return {
        "disponible": bool(remoto.get("modelo_cargado")),
        "estado": remoto.get("estado", "ok"),
        "modelo_version": remoto.get("modelo_version"),
        "dispositivo": remoto.get("dispositivo"),
        "imgsz": remoto.get("imgsz"),
        "procesados": remoto.get("procesados", 0),
        "ultimo_evento_en": remoto.get("ultimo_evento_en"),
        "cola_pendiente": cola,
        "memoria": memoria_bd,
        "memoria_corto": remoto.get("memoria_corto"),
        "error": remoto.get("error"),
    }


@router.post("/detectar")
def detectar_placa(
    datos: PruebaVisionEntrada,
    _: Actor = Depends(requiere(*ROLES_PERSONAS, tipo="usuario")),
):
    """Ejecuta el Agente de Visión en memoria sobre una imagen de prueba sin almacenarla en disco."""
    cuerpo = json.dumps({"imagen_base64": datos.imagen_base64}).encode("utf-8")
    req = urllib.request.Request(
        f"{config.vision_url.rstrip('/')}/detectar",
        data=cuerpo,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=35) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detalle = json.loads(exc.read().decode("utf-8")).get("detail")
        except Exception:
            detalle = None
        raise HTTPException(exc.code, detalle or "Error al procesar la imagen en el módulo de visión")
    except urllib.error.URLError:
        raise HTTPException(
            503,
            "El servicio de visión no está disponible. Verifique que el contenedor 'vision' esté activo.",
        )
