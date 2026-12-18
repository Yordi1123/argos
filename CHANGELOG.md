# Changelog

Todos los cambios relevantes de ARGOS se documentan aquí.

El formato sigue [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) y el proyecto usa
[Semantic Versioning](https://semver.org/lang/es/). Política completa en [docs/versionado.md](docs/versionado.md).

Secciones por versión: **Agregado**, **Cambiado**, **Obsoleto**, **Eliminado**, **Corregido**, **Seguridad**.

## [Sin publicar]

### Agregado
- **Integración del microcontrolador ESP32 y barreras láser (`agente/esp32.py`, `backend/app/routers/esp32.py`, `docs/esp32.md`):**
  - Servicio serial independiente en el host (115200 baudios, auto-detección `/dev/ttyUSB*`/`/dev/ttyACM*`, reconexión automática) compatible con firmware `v0.2` (`EV`, `DBG`, `INFO`, `FALLA`, más soporte automático a `CUT2`), manejo de desborde `micros()` 32-bit, modos `--modo maqueta|campo`, sincronización de sesión y enlace desacoplado con `POST 127.0.0.1:8090/capturar` (5 cuadros 1080p) y sidecars `.json` idempotentes.
  - Endpoints `/api/esp32/{estado,lectura}` para telemetría en tiempo real en memoria (sin almacenar tránsito legal en PostgreSQL) conectados al velocímetro, historial de 16 lecturas reales, alertas de obstrucción/falla de Barrera 1 y 2 y tarjetas de *Dispositivos* / *Configuración*.
- **Integración de cámara real (`agente/camara.py`, `scripts/camara.sh`, `backend/app/routers/camara.py`, `docs/camara.md`):**
  - Lector único V4L2 (`cv2.CAP_V4L2`) para cámara de celular vía `scrcpy` + `v4l2loopback`, resolviendo dinámicamente la etiqueta `CelularARGOS` en `/sys/class/video4linux/*/name` (bloqueando `/dev/video0` y `/dev/video1`) con reconexión automática ante caídas de señal.
  - Búfer circular en RAM de ~3 s a 1080p y punto de extensión local (`POST http://127.0.0.1:8090/capturar` y `ServicioCamara.capturar_ventana`) para persistir 5 cuadros (`t0 ± 2`) con escritura atómica y SHA-256 alrededor de `t_monotonic + desfase_camara_ms`, más modo CLI `--probar-captura [--registrar-evento]`.
  - Flujo en vivo MJPEG reducido (`640×360` @ 12 fps configurables, codificado bajo demanda solo cuando hay espectadores) en `/api/camara/stream` y `/api/camara/estado`, con proxy sin buffering en `nginx.conf`, límite estricto de 2 espectadores simultáneos (`429`) y revalidación periódica de sesión sin extender inactividad.
- **Evaluación multi-fotograma (hasta 5 cuadros) y respaldo profundo `DBNet+OCR` en el Agente de Visión (`vision/agente.py`, `vision.tsx`):**
  - Triaje rápido por nitidez Laplaciana (`triaje_nitidez`) con ligera prioridad al cuadro central `t0`, evaluación priorizada con corte temprano (`MAX_PASOS_MULTIFOTO = 6`) y registro del fotograma seleccionado en `TrazaAgente` (`escena.fotograma_seleccionado`). Se amplía la reserva de cola en `GET /api/cola` a 90 s para margen en CPU sin GPU.
  - Nuevo actuador deliberativo `exploracion_ocr_escena(dbnet+1280px)` (diagnóstico `RECUPERADO_OCR_ESCENA`) que se activa únicamente cuando YOLOv11s devuelve `0` cajas —permitiendo detectar y recortar placas en carritos a escala de maqueta o ángulos atípicos sin agregar latencia en vehículos reales donde YOLO acierta en el paso 1.
- **Soporte de calibración en maqueta (`agente/esp32.py`, `backend/app/routers/eventos.py`, `components.tsx`, `monitor.tsx`):** `--modo maqueta` configura `D=0.20 m`, `LIM=1 km/h`, `INC=0.1` y `VMIN=0`; el backend ajusta `vel_min` al límite de la sesión cuando `limite_kmh < 5` (manteniendo 5 km/h en campo) y el velocímetro/barras escalan automáticamente para límites `< 10 km/h`.
- Documentación maestra en [`docs/arquitectura.md`](docs/arquitectura.md): alcance funcional y límites del sistema, catálogo de módulos y roles, topología y modelo entidad-relación, matriz PEAS y especificación detallada de los 5 patrones de arquitectura agéntica implementados (Bucle Deliberativo/ReAct perceptual, Memoria de corto y largo plazo, Arquitectura Cognitiva con autocrítica, Self-Healing MAPE-K y Arquitectura Determinista).
- **Agente Inteligente de Visión Vial** (`vision/agente.py`, `vision/herramientas.py`, `vision/memoria.py` y `db/init/04_agente_vision.sql`): arquitectura deliberativa basada en modelo y utilidad (PEAS / MAPE-K) sobre YOLOv11s + RapidOCR, con sensores de escena (luminancia, contraluz, nitidez), repertorio de herramientas visuales en RAM (recuperación nocturna Gamma+CLAHE, compensación de contraluz, rectificación geométrica *deskew*, realce de nitidez, búsqueda multiescala a 1120 px e inspección de fotograma secundario), módulo de autocrítica (detección de múltiples placas en escena y consenso entre pasadas) y traza explicable paso a paso en *Detección de placas* y en cada *Expediente*.
- Memoria agéntica de dos niveles: memoria de corto plazo por sesión de captura y memoria de largo plazo (`GET /api/vision/memoria`) alimentada por los dictámenes humanos registrados en `revisiones` para autocalibrar la confianza del agente.
- Reserva atómica de cola (`FOR UPDATE SKIP LOCKED` + `reservado_hasta`) en `GET /api/cola` y escalamiento inmediato sin reintentos idénticos ante fallos irrecuperables o escenas ambiguas en `POST /api/eventos/{id}/analisis`.
- Módulo de visión real (`vision/`) con **YOLOv11s** (`yolov11s_placas.pt`, entrenado en Google Colab a 800×800 sobre placas peruanas) + **OCR offline** (`rapidocr-onnxruntime`), integrado como cuarto servicio en Docker Compose.
- Endpoints `/api/vision/estado` y `/api/vision/detectar` en el backend y tarjeta interactiva en *Monitoreo en tiempo real* para verificar el estado del modelo YOLOv11s y probar la detección de placas en memoria desde el navegador.
- Panel: sección propia **Detección de placas** en el menú (acceso también desde *Monitoreo en tiempo real*): se sube o arrastra la foto de un vehículo y YOLOv11s + OCR intenta detectar y leer la placa, sin crear eventos ni guardar la imagen.
- Dashboard: presentación renovada sin cambiar componentes ni estilo. Entrada animada (KPI que cuentan desde 0, sparklines y curva que se dibujan, donut que se completa en barrido, barras de estado que se llenan, tarjetas en cascada); curva de velocidades suave que ocupa toda su tarjeta; pestañas HOY / SEMANA / MES que cambian el gráfico; tabla sin desplazamiento horizontal (la columna "Límite" solo en la vista completa de Eventos).
- Dashboard compacto para laptops: cabecera, KPI, gráfico, donut y tabla más bajos para que en 1366×768 / 1536×864 casi todo se vea sin desplazarse (de ~1 670 px a ~1 110 px de alto). KPI en una sola franja (ícono, valor con tendencia y sparkline; el subtítulo pasa a tooltip), donut junto a su lista de estados, leyenda del gráfico bajo el título y filas de tabla más bajas.
- Monitoreo en tiempo real: video de la cámara del punto de control en la sección *Cámara óptica* (reloj REC y lectura del radar sobre la imagen) y lecturas del radar en vivo de demostración: corte de barrera 1 → barrera 2 → velocímetro que se desplaza hasta la nueva velocidad, estado dentro/sobre el límite, contador de vehículos y barras de las últimas lecturas. *Congelar* pausa video y lecturas.
- Detección de placas: animaciones que informan el proceso (barrido de escaneo mientras el modelo trabaja, marco que se cierra sobre la placa encontrada, lectura de la placa carácter a carácter, barras de confianza que se llenan con color según el nivel, esqueleto de carga y resultado que aparece por partes). Respetan "reducir movimiento".
- Parámetro `--foto` en `agente/simulador.py` para encolar eventos con fotografías reales hacia el servicio `vision`.
- Panel: saludo según la hora de Lima con el nombre de la persona, resumen real según su rol y "último ingreso" como aviso de seguridad; bienvenida y primeros pasos en el primer ingreso de un administrador.
- Panel: fondo propio abstracto ("la vía de noche") y modo claro real ("amanecer en la vía"); si no se eligió tema, sigue el del sistema.
- Administración: editar el nombre de una cuenta.
- Landing: video de vehículos circulando en el recuadro "Vista ilustrativa · punto de control" (720p, 4,3 MB, sin sonido, en bucle; respeta "reducir movimiento" del sistema y vuelve a la ilustración si el video no carga).
- Inicio de sesión con correo y contraseña. Las contraseñas se guardan solo como hash Argon2id.
- Cuentas creadas por un administrador con contraseña temporal (se muestra una vez) que se cambia obligatoriamente en el primer ingreso.
- Bloqueo de 15 min tras 5 intentos fallidos; el mensaje de error no revela si la cuenta existe.
- "Restablecer contraseña" en la administración de cuentas y "Cambiar contraseña" en el menú del perfil.
- Consola de cuentas: `python -m app.cuentas admin|restablecer|listar` para el primer administrador o emergencias.
- Sesiones del panel en el servidor con cookie `HttpOnly`/`SameSite=Strict`: 8 h máximo y cierre tras 30 min sin actividad; el sondeo automático no cuenta como actividad.
- Página real de administración de cuentas: crear, cambiar rol, desactivar y reactivar. Siempre queda al menos un administrador activo.
- Claves de API para servicios (`python -m app.claves crear|listar|rotar|revocar`).
- Menú y acciones según el rol (REVISOR, OPERADOR, ADMINISTRADOR), menú de perfil y cierre de sesión.
- Auditoría de ingresos, accesos denegados, cambios de contraseña y cambios de cuentas.
- Inicio de sesión con Google preparado como implementación futura: el panel muestra el botón como "Próximamente" mientras no haya `GOOGLE_CLIENT_ID`.

### Cambiado
- *Monitoreo en tiempo real*, *Dispositivos* y *Configuración*: reemplazados el video en bucle `monitoreo.mp4`, los datos fijos de `CAM-01` RTSP y la simulación de radar (`src/radar.ts`) por el flujo real de `CelularARGOS`, estados de señal/pausa/límite de espectadores y la telemetría real del ESP32 y barreras láser (mostrando *Sin conexión* cuando el servicio serial no está enlazado).
- Ordenamiento de listas en el panel (`App.tsx`, `GET /api/eventos`): *Dashboard* (*Eventos Recientes*), *Monitoreo* (*Flujo Reciente de Infracciones*), *Eventos Detectados* y *Evidencias* muestran por defecto los eventos más recientes primero (`ocurrido_en DESC`); la cola de *Revisión de placas* conserva el orden por prioridad D2 del backend, colocando los estados cerrados (`CONFIRMADO`/`DESCARTADO`) siempre debajo de los pendientes.
- Interfaz (Landing, Acceso y Panel): depuración editorial hacia un tono institucional y sobrio en trato formal; se eliminaron referencias de plantilla (*"Glassmorphism Dashboard V5"*), textos sobre-explicativos de arquitectura interna, jerga de base de datos en vistas de usuario, calificativos grandilocuentes (*"Arbitraje Pericial"*, *"Expediente Forense"*, *"dictamen homologado"*) y emojis en controles del sistema.
- **Rompe la API:** `POST /api/eventos/{id}/revision` ya no acepta `revisor_id`; el revisor es quien tiene la sesión abierta.
- **Rompe la API:** se elimina el encabezado `X-Actor`; el agente y el módulo de visión deben enviar `X-Api-Key`.
- **Rompe la API:** `POST /api/sesiones` ya no acepta `operador_id`; se toma de la sesión.
- **Rompe la API:** `GET/POST /api/usuarios` requieren rol ADMINISTRADOR; crear exige `nombre` y devuelve `contrasena_temporal`.
- La pantalla de acceso tiene un formulario real en lugar de campos ilustrativos.
- `agente/simulador.py` lee `ARGOS_CLAVE_AGENTE` y `ARGOS_CLAVE_VISION`.

### Eliminado
- Simulador de radar en el navegador (`frontend/argos-glass/src/radar.ts`), reemplazado por la telemetría real del ESP32 (`/api/esp32/estado`).
- Usuarios de demostración `@argos.local`: los que firmaron dictámenes quedan desactivados.

### Corregido
- Sincronización inicial de sesión en `agente/esp32.py`: se descartan las respuestas intermedias de `INFO,CONFIG` tras enviar comandos `--modo maqueta|campo` antes de consultar la configuración definitiva, evitando crear sesiones duplicadas al arrancar.
- Confirmación de eventos (`POST /api/eventos/{id}/revision`) y listado general (`GET /api/eventos`): el backend exige una placa válida al confirmar y proyecta `placa_final` corregida por el revisor sobre `placa_candidata` en tablas y exportaciones CSV.
- Dashboard en modo oscuro: íconos de KPI, pestaña activa y estados (Validado, Pendiente…) casi ilegibles; centro del donut translúcido; "No verificable" partido en dos líneas; etiqueta del límite encima de la curva. "Estado de evidencias del día de hoy" decía "hoy" pero contaba todos los eventos.
- Afirmaciones que el sistema no cumple: se quitaron "Certificado INACAL", "Cifrado AES-256", "12.8 GB de 256 GB", "Conformidad legal 100 % / D.S. N° 025-2021-MTC", "Firmas periciales homologadas", la cadena de custodia "Certificada" y el diagnóstico de hardware inventado. Configuración y Dispositivos muestran la calibración real de la sesión de captura (distancia, límite, incertidumbre, latencia) y el conteo real de fotografías; Reportes muestra el porcentaje de eventos con placa leída por IA.
- Velocímetro: el resplandor dejaba un rectángulo con bordes visibles (sobre todo en modo claro); ahora se desvanece por completo.
- Detección de placas: las fotos de más de ~750 KB fallaban con 413 porque nginx limita las peticiones a 1 MB; `/api/vision/detectar` ahora acepta hasta 15 MB.
- Servicio `vision` no arrancaba (`libxcb.so.1`): ultralytics instalaba OpenCV con interfaz gráfica; ahora la imagen usa solo la versión headless. Además, ya no publica el puerto 8001: su `/detectar` no tiene autenticación y solo se usa a través del backend.
- La tarjeta de pruebas de visión aparecía también dentro del detalle de un evento; queda solo en *Monitoreo en tiempo real*.
- La velocidad en la tabla de eventos casi no se leía en modo oscuro (rojo oscuro sobre vidrio oscuro); ahora usa un tono para cada tema.
- Cambiar el tema del panel alteraba la página de inicio: el tema ahora solo existe dentro del panel.
- Animaciones de rebote al pasar el mouse (tarjetas, botones, menú, logo): ahora solo cambian color, borde y sombra; transiciones de 150–200 ms y se respeta "reducir movimiento".
- Un espacio invisible al inicio o al final de la contraseña (al copiar y pegar) impedía entrar; ahora se ignoran al guardarla y al ingresar.
- Una contraseña con tildes o ñ podía no coincidir si el teclado las enviaba como letra + tilde combinada; ahora se normaliza (Unicode NFKC) antes de guardarla y de compararla.
- Un dictamen sobre un evento inexistente respondía 500; ahora 404. Un identificador mal formado responde 422.

### Seguridad
- Vista en vivo de cámara (`/api/camara/stream`): protegida con sesión `HttpOnly`, revalidación en PostgreSQL cada 25 s sin extender inactividad, tope de 2 espectadores simultáneos (`429`) y control de captura del host confinado estrictamente a `127.0.0.1:8090`. Las lecturas legales del ESP32 (bajo el límite) permanecen únicamente en RAM sin almacenarse en base de datos (Ley N.° 29733).
- Todos los endpoints de eventos, evidencias, cola y análisis exigen autenticación; antes eran públicos, incluidas las fotos de evidencia.
- Cada clave de servicio solo puede hacer lo suyo: el agente no lee eventos ni emite dictámenes, y la visión no registra eventos.
- Las escrituras con cookie se rechazan si vienen de un origen distinto al panel (defensa CSRF además de `SameSite`).

## [1.0.0-alpha.1] - 2026-11-23

Primera versión alpha: el flujo completo funciona con el simulador, sin hardware real.

### Agregado
- Backend FastAPI con máquina de estados de eventos, decisión D1 (recalcula la velocidad) y D2 (prioridad de revisión).
- Verificación SHA-256 de evidencias al registrarlas y cada vez que se sirven.
- Auditoría de solo inserción protegida por trigger en PostgreSQL.
- Simulador del agente de captura y del módulo de visión (`agente/simulador.py`).
- Panel de revisión ARGOS Glass conectado a la API: cola priorizada, expediente con foto verificada, cadena de custodia y dictámenes (confirmar, corregir, descartar, marcar no verificable).
- Landing page pública con la descripción del sistema.
- Docker Compose con `db`, `backend` y `frontend` (nginx como proxy de `/api`).
- Script de respaldo de base de datos y evidencias.
- Versión visible en el panel y en `GET /api/salud`.

### Pendiente para beta
- Inicio de sesión real (hoy el revisor es el primer usuario con rol REVISOR).
- Agente de captura real (ESP32 + cámara RTSP) y módulo de visión real (YOLO + OCR).

[Sin publicar]: https://github.com/Yordi1123/argos/compare/v1.0.0-alpha.1...develop
[1.0.0-alpha.1]: https://github.com/Yordi1123/argos/releases/tag/v1.0.0-alpha.1
