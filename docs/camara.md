# Integración de Cámara en Vivo y Captura de Evidencias (scrcpy + V4L2)

Guía operativa y técnica de la integración de la cámara del celular al sistema web ARGOS (`agente/camara.py`, `scripts/camara.sh`, `backend/app/routers/camara.py` y `vision/agente.py`).

---

## 1. Entorno validado y requisitos en el host

- **Estación local:** ThinkPad T490, Ubuntu 26.04.1 LTS (sin GPU).
- **Cámara:** celular Xiaomi Redmi Note 10 Pro (`M2101K6G`, Android 13) conectado por USB con depuración USB activa y modo *Transferencia de archivos*.
- **Software en el host:** `scrcpy` (probado en 3.3.4), `v4l2loopback`, `v4l2-ctl`, Python 3 con `python3-opencv` (`cv2`) y `numpy`.
- **Regla de dispositivo:** la webcam integrada suele ocupar `/dev/video0` y `/dev/video1`. Tanto `scripts/camara.sh` como `agente/camara.py` **bloquean explícitamente los índices 0 y 1** y resuelven dinámicamente el dispositivo buscando la etiqueta `CelularARGOS` en `/sys/class/video4linux/*/name`.

---

## 2. Arranque tras cada reinicio de la laptop

El módulo `v4l2loopback` no persiste por defecto tras reiniciar y el número `/dev/videoN` puede variar.

### Terminal 1 — Módulo V4L2 + `scrcpy`

```bash
./scripts/camara.sh
```

El script verifica si existe `CelularARGOS` en `/sys/class/video4linux/*/name`; si falta, ejecuta `sudo modprobe v4l2loopback exclusive_caps=1 card_label="CelularARGOS"` y lanza `scrcpy` con `--no-audio --no-playback --v4l2-sink=/dev/videoN`.

Opciones útiles:
```bash
./scripts/camara.sh --solo-modulo         # solo carga v4l2loopback y muestra /dev/videoN
./scripts/camara.sh --camera-id 5         # probar sensores traseros alternativos (0, 5, 6 o 7)
./scripts/camara.sh --size 1920x1080 --fps 30
```

> **Secure Boot:** si `modprobe v4l2loopback` falla tras un reinicio con *Operation not permitted*, el módulo necesita firma MOK o desactivar Secure Boot en BIOS.

### Terminal 2 — Servicio único de captura (`agente/camara.py`)

```bash
python3 agente/camara.py
```

> **Regla de lector único:** V4L2 solo admite un lector a la vez. No abras `ffplay`, Cheese ni scripts de prueba sobre `/dev/videoN` mientras corre `agente/camara.py`, o el dispositivo responderá *Device or resource busy*.

---

## 3. Reglas arquitectónicas implementadas

1. **Lector único V4L2:** `agente/camara.py` abre `/dev/videoN` con `cv2.VideoCapture(idx, cv2.CAP_V4L2)` (evita avisos de GStreamer). El navegador nunca accede a la cámara directamente.
2. **Búfer circular 1080p separado de la vista previa:** mantiene en RAM ~3 s de cuadros BGR a `1920×1080` (~30 fps) etiquetados con `time.monotonic()` y hora UTC. Toda evidencia fotográfica sale de este búfer en 1080p (calidad JPEG 95), **nunca** del flujo reducido.
3. **Vista en vivo bajo demanda (`640×360` @ 12 fps):** cuando no hay nadie viendo *Monitoreo en tiempo real* (`espectadores == 0`), el servicio no redimensiona ni codifica JPEG (0 % CPU de vista previa). Al abrir el módulo, codifica un único flujo `640×360` hacia `127.0.0.1:8000` (`POST /api/camara/ingesta` con `X-Api-Key`), y el backend lo distribuye por MJPEG (`GET /api/camara/stream`) hasta a **2 espectadores simultáneos** (`429` al tercero).
4. **Resiliencia y aislamiento del ESP32:** si `scrcpy` cae o se desconecta el USB, `agente/camara.py` reporta `sin_senal` al panel y reintenta abrir re-resolviendo `/dev/videoN` automáticamente sin afectar procesos de lectura serial del ESP32.
5. **Seguridad:**
   - `GET /api/camara/estado` y `GET /api/camara/stream` exigen sesión de usuario (`HttpOnly`, `SameSite=Strict`). El stream revalida la sesión en PostgreSQL cada 25 s sin extender el tiempo de inactividad.
   - El servidor local de control/captura de `agente/camara.py` escucha únicamente en `127.0.0.1:8090`.

---

## 4. Variables de configuración (`.env`)

| Variable | Defecto | Descripción |
| --- | --- | --- |
| `CAMARA_ETIQUETA` | `CelularARGOS` | Etiqueta V4L2 buscada en `/sys/class/video4linux/*/name`. |
| `CAMARA_DISPOSITIVO` | *(vacío)* | Ruta explícita opcional (nunca `/dev/video0` ni `/dev/video1`). |
| `CAMARA_ID_ANDROID` | `0` | ID de cámara en Android (`0` principal presumida; alternativas traseras `5`, `6`, `7`). |
| `CAMARA_ANCHO` / `CAMARA_ALTO` / `CAMARA_FPS` | `1920` / `1080` / `30` | Captura hacia el búfer circular de evidencia. |
| `CAMARA_PREVIEW_ANCHO` / `CAMARA_PREVIEW_ALTO` | `640` / `360` | Resolución reducida para el panel web. |
| `CAMARA_PREVIEW_FPS` / `CAMARA_PREVIEW_CALIDAD` | `12` / `75` | Tasa y calidad JPEG de la vista previa en vivo. |
| `CAMARA_EVIDENCIA_CALIDAD` | `95` | Calidad JPEG de los 5 fotogramas 1080p guardados en disco. |
| `CAMARA_BUFFER_SEGUNDOS` | `3.0` | Ventana del búfer circular en RAM (~530 MB a 1080p @ 30 fps). |
| `CAMARA_DESFASE_MS` | `0` | Desfase calibrado cámara–sensor en ms (**aún sin calibrar**). |
| `CAMARA_CONTROL_PUERTO` | `8090` | Puerto local (`127.0.0.1`) para `/salud` y `/capturar`. |
| `CAMARA_MAX_ESPECTADORES` | `2` | Máximo de pestañas viendo el stream MJPEG a la vez. |

---

## 5. Punto de extensión para el agente del ESP32 (5 cuadros alrededor de `T`)

Cuando el lector serial del ESP32 determine el instante `t_monotonic` del corte de la barrera 2 en reloj de la laptop, puede solicitar los 5 cuadros (`t0` + 2 anteriores + 2 posteriores) de dos formas:

### A. Llamada HTTP local (`127.0.0.1:8090`, procesos separados)

```http
POST http://127.0.0.1:8090/capturar
Content-Type: application/json

{
  "evento_id": "550e8400-e29b-41d4-a716-446655440000",
  "t_monotonic": 81234.567,
  "desfase_ms": 0.0,
  "anteriores": 2,
  "posteriores": 2
}
```

Respuesta (`201 Created`, o `200 OK` si el `evento_id` ya tenía evidencias guardadas):
- Guarda primero los archivos en `data/evidencias/YYYY-MM-DD/<evento_id>_{t0,m1,p1,m2,p2}.jpg` con escritura atómica y permisos de lectura `0644`.
- Calcula el `sha256` de cada archivo y devuelve `evidencias` con `t0` primero, listo para enviarse en el cuerpo de `POST /api/eventos`.
- Si `t_monotonic` acaba de ocurrir, espera brevemente (hasta `0.35 s`) para incluir los 2 cuadros posteriores (`p1`, `p2`).

### B. Importación directa en Python

`ServicioCamara.capturar_ventana(evento_id=..., t_monotonic=..., desfase_ms=..., anteriores=2, posteriores=2)` ofrece exactamente el mismo contrato en memoria.

### Prueba rápida sin ESP32

Con `scrcpy` y `python3 agente/camara.py` activos:

```bash
# 1. Solo guardar 5 fotogramas 1080p y verificar SHA-256 + nitidez
python3 agente/camara.py --probar-captura

# 2. Guardar 5 fotogramas y registrar un evento de prueba para que lo procese `vision`
python3 agente/camara.py --probar-captura --registrar-evento
```

El agente de visión (`vision/agente.py`) ejecuta un **triaje rápido por nitidez Laplaciana** sobre hasta 5 fotogramas (~130 ms en CPU), evalúa primero el más nítido con prioridad leve hacia `t0`, activa el respaldo profundo `exploracion_ocr_escena` (`DBNet+OCR` a 1280 px) si YOLOv11s no detecta carrocería completa (p. ej. carritos a escala en maqueta) y deja constancia en `TrazaAgente` del fotograma seleccionado.

> Para el flujo completo disparado por las barreras láser, ver [`docs/esp32.md`](esp32.md).

---

## 6. Pendiente por verificar en campo con el ESP32

- **Marca temporal de corte en firmware ESP32:** el firmware v0.1 envía `EV,...` cuando el vehículo ya liberó ambas barreras (esa hora de llegada **no** sirve para elegir el cuadro). Antes de enlazar el disparo automático, definir con el equipo entre:
  - **(a) Recomendada:** emitir `CUT2,t2_us` inmediatamente al cortar la barrera 2 para registrar `time.monotonic()` al llegar por serial.
  - **(b)** Estimar el desfase de relojes ESP32 ↔ laptop periódicamente y convertir `t2_us` a `time.monotonic()`.
- **Calibración del desfase (`CAMARA_DESFASE_MS`):** cortar la barrera 2 unas 20 veces con el **LED rojo (GPIO 23, 0.1 s)** dentro del encuadre, medir la diferencia entre el encendido del LED y el evento, tomar la **mediana** y verificar variación `< 1 cuadro (~33 ms)`.
- **Validación óptica:** confirmar visualmente que `--camera-id=0` sea la cámara principal, medir nitidez con vehículos en movimiento (plan B si hay estela: *IP Webcam* con control de obturación) y comprobar tamaño de placa en píxeles (meta ~100 px de ancho).
