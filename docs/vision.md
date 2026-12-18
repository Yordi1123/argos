# Agente Inteligente de Visión Vial (PEAS · Bucle Deliberativo · YOLOv11s + OCR)

Este documento describe la arquitectura del **Agente Inteligente de Visión Vial** de ARGOS: cómo percibe su entorno, selecciona herramientas perceptuales, utiliza memoria de corto y largo plazo, aplica autocrítica y entrega una propuesta explicable al revisor humano.

> **Principio invariable:** el agente inteligente **diagnostica, propone, calibra y prioriza**; nunca confirma ni descarta una infracción por sí solo. La decisión final siempre la toma una persona autorizada en el panel.

---

## 1. Matriz PEAS (Russell & Norvig)

| Dimensión | Implementación en ARGOS |
| --------- | ----------------------- |
| **P — Performance** *(Rendimiento)* | Exactitud de lectura frente a `placa_final` validada por humanos, calibración empírica de confianza, detección oportuna de ambigüedad multi-vehículo (`INCIERTO`), utilidad de priorización de cola (`puntaje_utilidad` D2), resolución en 1 paso (~2 s) para capturas nítidas e integridad SHA-256 al 100 %. |
| **E — Environment** *(Entorno)* | Tramo vial con flujo vehicular a velocidades variables, cambios de luz (día, penumbra, noche, contraluz), desenfoque por movimiento, ángulos variables y presencia ocasional de múltiples vehículos; estación local aislada sin nube bajo la **Ley N.° 29733**. |
| **A — Actuators** *(Actuadores)* | **Internos (RAM):** triaje rápido por nitidez Laplaciana sobre hasta 5 cuadros (`t0 ± 2`), re-escalado multiescala (`800/1120 px`), recuperación nocturna (`Gamma + CLAHE`), compensación de contraluz, rectificación geométrica de inclinación (*deskew*), realce de nitidez (*unsharp*) y respaldo profundo `exploracion_ocr_escena` (`DBNet+SVTR` a `1280 px`) cuando YOLO devuelve 0 cajas.<br>**Externos:** publicación de propuesta, traza y diagnóstico en `POST /api/eventos/{id}/analisis`, actualización de memoria de sesión y visualización explicable en el panel. |
| **S — Sensors** *(Sensores)* | **Campo (D1):** barreras ópticas con ESP32 ($t_1, t_2, dur_1, dur_2$ en $\mu\text{s}$) + cámara virtual V4L2 `CelularARGOS` (5 cuadros 1080p) + calibración sincronizada de sesión.<br>**Escena:** medidores de luminancia, rango dinámico/contraluz y nitidez (varianza del Laplaciano).<br>**Estado/Supervisión:** cola reservada (`GET /api/cola`, *lease* 90 s), intentos previos (`analisis`) e historial de dictámenes humanos (`GET /api/vision/memoria`). |

En la taxonomía clásica de agentes inteligentes, corresponde a un **Agente Basado en Modelo y en Utilidad con Supervisión Humana (*Model-Based, Utility-Based Agent with Human-in-the-Loop*)**.

---

## 2. Módulos y archivos clave

| Archivo | Función |
| ------- | ------- |
| `vision/modelos/yolov11s_placas.pt` | Pesos entrenados a 800×800 sobre placas peruanas (fuera de git). |
| `vision/herramientas.py` | Sensores de escena (`diagnosticar_escena`) y actuadores visuales en memoria (`corregir_baja_luz`, `compensar_contraluz`, `realzar_nitidez`, `rectificar_inclinacion`, `preparar_recorte_ocr`). |
| `vision/memoria.py` | `MemoriaCortoPlazo` (régimen lumínico y herramientas eficaces en la sesión actual) y `MemoriaLargoPlazo` (calibración Bayesiana alimentada por dictámenes humanos). |
| `vision/agente.py` | Clase `AgenteVisionVial`: triaje por nitidez de hasta 5 fotogramas, planificador, bucle deliberativo acotado (`MAX_PASOS = 4` / `6` multi-foto), respaldo profundo `exploracion_ocr_escena` (`DBNet+OCR`) y módulo crítico de autocrítica. |
| `vision/detector.py` | Fachada pública compatible (`DetectorPlacas = AgenteVisionVial`). |
| `vision/servicio.py` | Consumidor continuo de cola con *backoff* exponencial + servidor HTTP interno (`:8001`, `/salud` y `/detectar`). |
| `db/init/04_agente_vision.sql` | Columnas `diagnostico`, `escena`, `pasos` en `analisis` y `reservado_hasta` en `eventos`. |
| `backend/app/routers/eventos.py` | Reclamo atómico `FOR UPDATE SKIP LOCKED` en `/api/cola`, bucle MAPE-K en `/analisis` y proyección de `placa_final`. |
| `backend/app/routers/vision.py` | `GET /api/vision/memoria`, `GET /api/vision/estado` y `POST /api/vision/detectar`. |
| `frontend/argos-glass/src/vision.tsx` | Panel interactivo y componente reutilizable `TrazaAgente` para mostrar escena y pasos ejecutados. |

---

## 3. Ciclo Deliberativo y Autocrítica (`AgenteVisionVial`)

```mermaid
flowchart TD
    A["Bytes / Evidencias del evento"] --> B["Monitor de Escena (Luminancia, Contraste, Nitidez)"]
    B --> C["Planificador + Memoria Corto Plazo"]
    C --> D["Paso k (k <= 4): Ejecutar herramienta de cuadro"]
    D --> E{"¿Cajas localizadas?"}
    E -->|"0 cajas"| F{"¿Quedan herramientas (baja luz, contraluz, 1120px, foto #2)?"}
    F -->|"Sí"| D
    F -->|"No"| X["Diagnóstico SIN_PLACA_* (irrecuperable si agotó multiescala)"]
    E -->|"Al menos 1 caja"| G{"¿Lectura SIIV confiable y sin 2da placa?"}
    G -->|"No (caja hallada, OCR débil)"| H["Replanificación reactiva: restaurar_roi (enderezar + nitidez + CLAHE)"]
    H --> I["Módulo Crítico (Autocrítica)"]
    G -->|"Sí (corte temprano)"| I
    I --> J{"¿Múltiples placas distintas en escena?"}
    J -->|"Sí"| K["AMBIGUEDAD_MULTIPLES_PLACAS -> INCIERTO obligatorio"]
    J -->|"No"| L["Calibrar confianza con Memoria Largo Plazo -> Propuesta + Traza"]
```

### 3.1 Triaje multi-fotograma y replanificación reactiva (ahorro de CPU)
- **Triaje rápido sobre hasta 5 cuadros (`t0 ± 2`):** cuando el agente de captura entrega 5 fotogramas 1080p, `analizar_archivos` calcula primero la nitidez Laplaciana de cada uno (~130 ms totales en CPU, sin ejecutar YOLO), ordena priorizando mayor nitidez con ligera bonificación al cuadro central `t0`, registra el paso `triaje_nitidez(N_fotos)` y anota `fotograma_seleccionado` en `escena`.
- **Caso nítido (~75 % del tráfico vial):** el Paso 1 (`yolo_estandar(800px)+ocr`) obtiene formato peruano SIIV válido con alta confianza y **corta el bucle de inmediato** (~1–2 s en CPU).
- **Caja hallada pero texto ilegible o dudoso:** el agente observa que YOLOv11s ya localizó la placa, por lo que **no vuelve a ejecutar YOLO sobre toda la imagen**; en su lugar invoca `restaurar_roi` aplicando rectificación de inclinación (*deskew*), realce de nitidez (*unsharp*) y contraste adaptativo sobre el recorte.
- **0 cajas localizadas por YOLOv11s:** invoca actuadores de cuadro completo según el perfil de escena (`recuperacion_baja_luz`, `compensacion_contraluz` o `yolo_multiescala(1120px)`). Si aun así YOLO no localiza ninguna caja (p. ej. **carritos a escala de maqueta** o ángulos sin carrocería completa), activa el actuador de respaldo profundo **`exploracion_ocr_escena(dbnet+1280px)`** (`RapidOCR DBNet + SVTR`), que filtra estrictamente candidatos alfanuméricos de placa, expande el marco si detecta `"PERU"` arriba, hace re-OCR en 1080p sobre el recorte y reporta `RECUPERADO_OCR_ESCENA` (0 ms de sobrecosto cuando YOLO sí localiza caja en el Paso 1). En eventos con varios fotogramas, evalúa los siguientes del triaje dentro de `MAX_PASOS_MULTIFOTO = 6`.

### 3.2 Módulo Crítico (Autocrítica)
1. **Detección de ambigüedad multi-vehículo:** agrupa detecciones espacialmente independientes ($\text{IoU} < 0.30$). Si dos vehículos presentan placas legibles distintas en el mismo encuadre, el agente **no elige una en silencio**: reporta `AMBIGUEDAD_MULTIPLES_PLACAS` y el backend deriva el evento a `INCIERTO` con el detalle de las placas en conflicto.
2. **Consenso entre pasadas:** refuerza ligeramente lecturas confirmadas por dos herramientas independientes y modera la confianza cuando dos pasadas discrepan en algún carácter.
3. **Autocalibración supervisada (Memoria de Largo Plazo):** pondera la confianza bruta con la fiabilidad empírica real medida sobre los eventos ya dictaminados por revisores humanos en PostgreSQL (con suavizado Bayesiano $\text{Beta}(8, 1)$ cuando aún hay pocas muestras).

---

## 4. Cola Atómica y Self-Healing MAPE-K

1. **Reclamo concurrente seguro (`GET /api/cola`):** usa `FOR UPDATE SKIP LOCKED` y bloquea cada evento por 90 s (`reservado_hasta`), dando margen suficiente para evaluación multi-fotograma en CPU sin GPU. Si un contenedor cae en mitad del análisis, la reserva expira sola y el evento vuelve a procesarse sin intervención manual.
2. **Eliminación de reintentos ciegos (`POST /api/eventos/{id}/analisis`):**
   - Si el archivo está corrupto (`ARCHIVO_CORRUPTO`) o hay conflicto multi-placa (`ambiguo=True`), pasa a `INCIERTO` en el **intento 1**.
   - Si en el intento 1 no se localizó placa en pase estándar, el intento 2 recibe `ultimo_diagnostico` y escala directamente a búsqueda multiescala (`1120 px`) + recuperación fotométrica; si aun así no hay placa, marca `irrecuperable=True` y pasa a `INCIERTO` con la causa ambiental diagnosticada (`SIN_PLACA_NOCTURNA`, `SIN_PLACA_CONTRALUZ`, `SIN_PLACA_DESENFOQUE`).

---

## 5. Seguridad y Privacidad (Ley N.° 29733)

- **Evidencia original intocable:** todas las mejoras fotométricas y geométricas ocurren sobre copias temporales en RAM; `data/evidencias/` permanece montado en `:ro` con verificación SHA-256 estricta.
- **Inspección interactiva efímera:** las imágenes probadas en *Detección de placas* no crean eventos ni se escriben en disco.
- **Aislamiento de autoridad:** el agente opera con clave de rol `VALIDACION_IA`; la transición a `CONFIRMADO` o `DESCARTADO` exige siempre sesión humana (`REVISOR` o `ADMINISTRADOR`).
