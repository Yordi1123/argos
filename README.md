# ARGOS · Sistema de detección de exceso de velocidad

Prototipo experimental (Ingeniería de Software II, UNS 2026-II). Detecta posibles excesos
de velocidad con dos barreras láser y un ESP32, guarda evidencia trazable y propone una
placa candidata para que **una persona autorizada tome la decisión final**.

## Arquitectura

```
                        Laptop de campo (Ubuntu / host)
┌────────────────────────────────────────────────────────────────────────┐
│  FUERA de Docker                              Docker Compose           │
│  ┌────────────────────┐    HTTP/127.0.0.1    ┌─────────┐  SQL  ┌────┐ │
│  │ agente/esp32.py    │ ───────────────────► │ backend │ ────► │ db │ │
│  │ (USB serial v0.2)  │    :8000 /api/*      │ FastAPI │       │PG16│ │
│  └────────┬───────────┘                      └────▲────┘       └────┘ │
│           │ POST :8090/capturar                   │ /api   ▲          │
│           ▼                                  ┌────┴─────┐  │ cola     │
│  ┌────────────────────┐   ingesta 640×360    │ frontend │ ┌┴───────┐  │
│  │ agente/camara.py   │ ───────────────────► │  nginx   │ │ vision │  │
│  │ (scrcpy · V4L2)    │                      │  :8080   │ │YOLO+OCR│  │
│  └────────┬───────────┘                      └──────────┘ └────────┘  │
│           │ escribe 5 JPG 1080p + SHA-256         ▲            ▲      │
│           ▼                                       │            │      │
│   data/evidencias/ ──────── (solo lectura :ro) ───┴────────────┘      │
└────────────────────────────────────────────────────────────────────────┘
```

| Servicio | Tecnología | Responsabilidad | Puerto |
| --- | --- | --- | --- |
| `db` | PostgreSQL 16 | Eventos, estados, evidencias (con SHA-256), análisis, revisiones, auditoría inmutable | 127.0.0.1:5432 |
| `backend` | Python 3.12 + FastAPI | API REST, máquina de estados, decisión D2, memoria y verificación de integridad | 127.0.0.1:8000 |
| `vision` | Python 3.12 + Agente Deliberativo (YOLOv11s + RapidOCR) | Diagnóstico de escena, herramientas perceptuales, autocrítica y memoria sobre `EN_COLA` | solo red interna |
| `frontend` | React + TypeScript + nginx | Panel de revisión humana | 127.0.0.1:8080 |

- **Alcance, funcionalidades, matriz PEAS y patrones agénticos (Deliberativo/ReAct, Memoria, Cognitivo, Self-Healing MAPE-K y Determinista):** [`docs/arquitectura.md`](docs/arquitectura.md).
- **Detalle operativo del agente de visión y pruebas locales:** [`docs/vision.md`](docs/vision.md).
- **Integración de cámara del celular (scrcpy + V4L2, búfer 1080p y vista en vivo):** [`docs/camara.md`](docs/camara.md).
- **Integración del circuito ESP32 + barreras láser (USB serial v0.2):** [`docs/esp32.md`](docs/esp32.md).

**¿Por qué el agente de captura no está en Docker?** Necesita el puerto USB serial del ESP32
y baja latencia con la cámara. Docker Desktop en Windows y macOS no expone dispositivos USB a
los contenedores. El agente corre directamente en la laptop, guarda la foto en
`data/evidencias/` **antes** de llamar al backend, y el backend monta esa carpeta en solo lectura.

## Puesta en marcha

Requisitos: Docker Desktop (o Docker Engine + Compose v2) y Python 3.10+ para el agente.

```bash
cp .env.example .env          # cambiar POSTGRES_PASSWORD
docker compose up -d --build
docker compose ps             # los cuatro servicios deben estar "healthy" (vision necesita vision/modelos/yolov11s_placas.pt)

# Primer administrador (una sola vez): imprime una contraseña temporal que se cambia al ingresar
docker compose exec backend python -m app.cuentas admin tu@gmail.com "Nombre Apellido"

# Claves de los servicios (una sola vez): copia cada línea ARGOS_CLAVE_... que se imprime a tu .env
docker compose exec backend python -m app.claves crear agente OPERADOR
docker compose exec backend python -m app.claves crear vision VALIDACION_IA
```

- Panel: http://localhost:8080 (ingresa con el correo y la contraseña temporal del paso anterior)
- Documentación interactiva de la API: http://localhost:8000/docs

### Operación con hardware real (cámara del celular + ESP32)

Con los contenedores Docker saludables y `ARGOS_CLAVE_AGENTE` configurada en `.env`, abre 3 terminales en la raíz del proyecto:

```bash
# Terminal 1: cámara virtual V4L2 (CelularARGOS) + scrcpy
./scripts/camara.sh

# Terminal 2: lector único V4L2 (búfer circular 1080p + vista previa 640×360 bajo demanda)
python3 agente/camara.py

# Terminal 3: lector serial del ESP32 (elige maqueta o campo)
python3 agente/esp32.py --modo maqueta          # D=0.20 m, LIM=1 km/h, INC=0.1, VMIN=0
# python3 agente/esp32.py --modo campo          # D=3.00 m, LIM=40 km/h, VMIN=5
```

- Detalle de cámara, parámetros `.env`, prueba `--probar-captura` y calibración: [`docs/camara.md`](docs/camara.md).
- Detalle de protocolo ESP32 v0.2, permisos `dialout` y modos de prueba: [`docs/esp32.md`](docs/esp32.md).

### Probar sin hardware

```bash
python agente/simulador.py --eventos 8 --analizar   # usa ARGOS_CLAVE_AGENTE y ARGOS_CLAVE_VISION del .env
python agente/simulador.py --foto ruta/fotos/       # fotos reales: las analiza el servicio vision (sin --analizar)
```

Crea una sesión, genera fotos sintéticas, registra los eventos y simula el módulo de visión.
Los eventos aparecen en el panel en la pestaña **Por revisar**.

## Inicio de sesión y claves

Las personas entran con **correo y contraseña** de una cuenta que creó un administrador en
*Administración de usuarios*. Los servicios (agente de captura, módulo de visión) usan una clave de API cada uno.

| Quién | Cómo se autentica | Qué puede hacer |
| --- | --- | --- |
| `ADMINISTRADOR` | Correo + contraseña | Todo, incluida la gestión de cuentas |
| `REVISOR` | Correo + contraseña | Ver eventos y emitir dictámenes |
| `OPERADOR` | Correo + contraseña | Ver eventos (solo lectura), abrir y cerrar jornadas |
| Agente de captura (cámara / ESP32) | `X-Api-Key` (rol `OPERADOR`) | Abrir jornadas, enviar telemetría/video en vivo y registrar eventos |
| Módulo de visión | `X-Api-Key` (rol `VALIDACION_IA`) | Leer la cola y registrar análisis |

- **Contraseñas:** solo se guarda su hash Argon2id. Mínimo 10 caracteres y distinta del correo.
- **Cuentas nuevas:** el administrador las crea y ARGOS genera una contraseña temporal que se muestra **una vez**
  y se entrega en persona. En el primer ingreso el panel exige cambiarla; hasta entonces el backend no permite nada más.
- **Olvido o bloqueo:** tras 5 intentos fallidos la cuenta se bloquea 15 min. Un administrador puede
  *Restablecer contraseña* (genera otra temporal, desbloquea y cierra sus sesiones).
- **Sesión:** cookie `HttpOnly` que dura una jornada (8 h) y se cierra tras 30 min sin actividad. Cambiar el rol,
  desactivar una cuenta o restablecer su contraseña cierra sus sesiones al instante.
- **Firma:** quien emite un dictamen es siempre la persona con la sesión abierta; el backend ignora cualquier
  identidad enviada en la petición.
- **Sin acceso de administrador** (p. ej. se olvidó la única contraseña de admin):
  `docker compose exec backend python -m app.cuentas restablecer <correo>` o `... admin <correo> "Nombre"`.
  `python -m app.cuentas listar` muestra las cuentas.

### Google (implementación futura)

El panel muestra *Continuar con Google* como **próximamente**. El código ya existe (`POST /api/auth/google`):
si algún día se completa `GOOGLE_CLIENT_ID` en `.env`, el botón se vuelve funcional para las cuentas ya creadas
por un administrador. Pasos en Google Cloud cuando se retome:

1. <https://console.cloud.google.com/> → crear proyecto → **Google Auth Platform** → *Branding* (nombre y email de soporte).
2. *Audience* → **External** → **Publish app** (con `openid`, `email` y `profile` no exige verificación).
3. *Clients* → **Web application** con orígenes `http://localhost`, `http://localhost:8080` y `http://localhost:5173`.
4. Copiar el **Client ID** a `GOOGLE_CLIENT_ID` y `docker compose up -d backend`.

### Claves de servicio

```bash
docker compose exec backend python -m app.claves listar
docker compose exec backend python -m app.claves rotar agente     # nueva clave, invalida la anterior
docker compose exec backend python -m app.claves revocar vision
```

La clave se muestra una sola vez; en la base solo queda su SHA-256.

### Base de datos existente

`db/init/` solo se ejecuta al crear el volumen. Para aplicar la autenticación a una base que ya tenía datos:

```bash
docker compose exec -T db psql -U argos -d argos -v ON_ERROR_STOP=1 < db/init/02_autenticacion.sql
docker compose exec -T db psql -U argos -d argos -v ON_ERROR_STOP=1 < db/init/03_contrasenas.sql
docker compose exec -T db psql -U argos -d argos -v ON_ERROR_STOP=1 < db/init/04_agente_vision.sql
```

## Ciclo de vida de un evento

```
EVIDENCIA_GUARDADA → EN_COLA → ANALIZADO → EN_REVISION → CONFIRMADO | DESCARTADO
                        └─ (3 fallos de análisis) ─────► INCIERTO ─► revisión humana
```

- **D1 (agente, en línea):** solo se envían mediciones válidas que superan límite + incertidumbre.
  El backend recalcula la velocidad con la distancia calibrada de la sesión y rechaza las que no superan el umbral.
- **D2 (backend, diferida):** con la placa y su confianza calcula un puntaje de prioridad
  (`0.6·confianza + 0.4·margen sobre el límite`, a la mitad si la placa no tiene formato válido).
  **No decide**: solo ordena la cola del revisor.
- **Decisión humana:** solo usuarios con rol `REVISOR` o `ADMINISTRADOR`.

## Garantías de trazabilidad

| Garantía | Cómo se cumple |
| --- | --- |
| La evidencia existe antes del análisis | El agente guarda la foto y luego registra; el backend verifica que el archivo exista |
| La evidencia no fue alterada | SHA-256 al registrar y de nuevo cada vez que se sirve; si no coincide, responde 409 |
| No hay eventos duplicados | El agente genera el ID; reenviar el mismo evento devuelve el existente |
| Nada se pierde si el backend cae | El agente deja un `.json` junto a la foto; `--reenviar` lo envía después |
| El historial no se puede reescribir | La tabla `auditoria` tiene un trigger que bloquea UPDATE y DELETE |
| Transiciones válidas | Máquina de estados en `backend/app/estados.py`; estados finales no cambian |

## API principal

| Método | Ruta | Quién (autenticación) |
| --- | --- | --- |
| `GET` | `/api/salud` | Público: estado y versión |
| `POST` | `/api/auth/ingresar` | Público: correo + contraseña → sesión |
| `POST` | `/api/auth/contrasena` | Sesión: cambiar la propia contraseña |
| `GET` | `/api/auth/yo` · `POST` `/api/auth/salir` | Sesión |
| `GET` · `POST` | `/api/auth/config` · `/api/auth/google` | Público · futuro: Google (503 sin `GOOGLE_CLIENT_ID`) |
| `GET` `POST` `PATCH` | `/api/usuarios` | ADMINISTRADOR (crear devuelve la contraseña temporal) |
| `POST` | `/api/usuarios/{id}/contrasena` | ADMINISTRADOR: restablecer contraseña |
| `POST` | `/api/sesiones` · `/api/sesiones/{id}/cerrar` | Agente u OPERADOR/ADMINISTRADOR: jornada con distancia, límite y latencia |
| `POST` | `/api/eventos` | Agente de captura (clave `OPERADOR`) |
| `GET` | `/api/cola` | Agente de visión (clave `VALIDACION_IA`): reclamo atómico `SKIP LOCKED` |
| `GET` | `/api/vision/memoria` | Agente de visión o ADMINISTRADOR: calibración histórica |
| `POST` | `/api/eventos/{id}/analisis` | Agente de visión: resultado, diagnóstico y traza de pasos |
| `GET` · `POST` | `/api/vision/estado` · `/api/vision/detectar` | Personas con sesión: telemetría del agente y prueba en RAM |
| `POST` | `/api/camara/estado` · `/api/camara/ingesta` | Servicio de captura (clave `OPERADOR`): telemetría y vista previa `640×360` bajo demanda |
| `GET` | `/api/camara/estado` · `/api/camara/stream` | Personas con sesión: estado real y flujo MJPEG (máx. 2 espectadores) |
| `POST` | `/api/esp32/estado` · `/api/esp32/lectura` | Agente ESP32 (clave `OPERADOR`): estado de barreras y lecturas en vivo |
| `GET` | `/api/esp32/estado` | Personas con sesión: telemetría real del radar, barreras e historial |
| `GET` | `/api/eventos?estado=` · `/api/eventos/{id}` | Personas con sesión (cualquier rol) |
| `POST` | `/api/eventos/{id}/revision` | REVISOR o ADMINISTRADOR (el revisor sale de la sesión) |
| `GET` | `/api/evidencias/{id}/archivo` | Personas con sesión: foto verificada por hash |

## Respaldo al cierre de cada sesión

```bash
./scripts/respaldo.sh            # crea respaldos/argos_AAAAMMDD_HHMMSS/
```

Incluye el volcado de la base, las evidencias comprimidas y un `SHA256SUMS`.

## Estructura

```
argos/
├── docker-compose.yml
├── .env.example
├── docs/{arquitectura,vision,camara,esp32,versionado}.md
├── db/init/01..04_*.sql       # esquema, autenticación, contraseñas y agente de visión
├── backend/                   # FastAPI (API, máquina de estados, D1/D2, seguridad)
│   └── app/{main,config,db,estados,esquemas,auth,contrasenas,cuentas,claves}.py
│       └── routers/{auth,usuarios,sesiones,eventos,vision,camara,esp32}.py
├── vision/                    # Agente Inteligente de Visión Vial (YOLOv11s + RapidOCR DBNet/SVTR)
│   └── {agente,herramientas,memoria,detector,servicio}.py, modelos/
├── frontend/argos-glass/      # React 19 + TS → nginx (proxy /api y /api/camara/stream)
├── agente/
│   ├── camara.py              # lector único V4L2, búfer 1080p, /capturar (5 cuadros) y preview 640×360
│   ├── esp32.py               # lector serial ESP32 v0.2 (+ CUT2), D1, telemetría y sidecars
│   └── simulador.py           # pruebas del pipeline sin hardware (sintéticas o --foto)
├── scripts/{camara,respaldo,version}.sh
└── data/evidencias/           # fotos 1080p selladas con SHA-256 (fuera de git)
```

## Pendiente antes del piloto

- [x] **Autenticación.** Correo + contraseña (Argon2id) para personas, claves de API para servicios.
- [x] **Módulo de visión real (`vision/`).** YOLOv11s entrenado para placas peruanas + OCR offline usando `GET /api/cola` y `POST /api/eventos/{id}/analisis`.
- [x] **Servicio de cámara (`agente/camara.py`, `scripts/camara.sh`).** Lector único V4L2 (`scrcpy` + `v4l2loopback`), búfer circular 1080p con extracción de 5 cuadros (`t0 ± 2`), vista previa MJPEG `640×360` autenticada (máx. 2 espectadores) y triaje multi-fotograma en `vision/`.
- [x] **Lector serial ESP32 (`agente/esp32.py`).** Protocolo firmware v0.2, telemetría en vivo (`/api/esp32/*`), D1 en origen y enlace desacoplado con `/capturar` (5 cuadros 1080p) y `/api/eventos`.
- [ ] Inicio de sesión con Google (código listo; falta configurar Google Cloud).
- [ ] Calibración de desfase cámara–sensor (`CAMARA_DESFASE_MS`) con el LED rojo (GPIO 23) y parche opcional `CUT2` (`v0.3`) en firmware ESP32.
- [ ] Cambiar la contraseña de `.env` y rotar las claves de servicio en la laptop del piloto.
- [ ] Definir el plazo de conservación de evidencias (Ley N.° 29733).
