# Alcance, Funcionalidades y Arquitectura Agéntica de ARGOS

Documento maestro de ingeniería de **ARGOS (Sistema de Detección y Revisión Vial Asistido por un Agente Inteligente de Visión)**. Consolida la definición de alcance, el catálogo funcional, la topología distribuida, el modelo formal **PEAS** y la implementación de los **5 patrones de arquitectura agéntica** en el código fuente.

---

## 1. Propósito y Alcance del Proyecto

### 1.1 Propósito
ARGOS tiene como objetivo detectar excesos de velocidad vehicular en puntos de control mediante medición óptica sincronizada, resguardar evidencia fotográfica verificable criptográficamente y asistir la identificación de placas vehiculares peruanas mediante un **Agente Inteligente de Visión Vial**, garantizando por diseño que **toda decisión final (confirmación, corrección o descarte) sea tomada y firmada exclusivamente por un revisor humano autorizado**.

### 1.2 Dentro del alcance actual (implementado)
- **Gestión de sesiones calibradas de campo:** apertura y cierre de jornadas con ubicación, distancia entre barreras (`distancia_m`), límite vial (`limite_kmh`), margen de incertidumbre (`incertidumbre_kmh`) y latencia de cámara (`backend/app/routers/sesiones.py`).
- **Validación física en dos niveles (D1) e ingesta idempotente:** filtrado en origen y recálculo autoritativo de velocidad en el servidor a partir de $t_1$ y $t_2$ ($\mu\text{s}$), verificación de existencia e integridad **SHA-256** de cada fotografía y tolerancia a desconexiones mediante archivos *sidecar* `.json` (`agente/simulador.py`, `backend/app/routers/eventos.py`).
- **Agente Inteligente de Visión Vial (`vision/`):** agente deliberativo 100 % local en CPU sobre `YOLOv11s + RapidOCR`, con sensores internos de escena, repertorio de actuadores perceptuales en memoria RAM, replanificación reactiva, módulo de autocrítica, memoria de corto y largo plazo, y generación de traza explicable paso a paso (`vision/agente.py`, `vision/herramientas.py`, `vision/memoria.py`).
- **Priorización basada en utilidad (D2):** cálculo determinista de `puntaje_utilidad` combinando confianza calibrada y margen de exceso sobre el límite para ordenar la atención del revisor sin decidir por cuenta propia.
- **Máquina de estados y cadena de custodia inmutable:** control transaccional de transiciones con bloqueo pesimista (`FOR UPDATE`) y registro en tabla `auditoria` protegida contra modificaciones o borrados mediante *trigger* en PostgreSQL (`backend/app/estados.py`, `db/init/01_esquema.sql`).
- **Seguridad y control de accesos institucional:** autenticación de personas con Argon2id, contraseñas temporales de un solo uso con cambio forzoso en el primer ingreso, bloqueo tras 5 intentos fallidos, sesiones en servidor con cookies `HttpOnly`/`SameSite=Strict`, defensa CSRF por origen y claves `X-Api-Key` segregadas por rol para servicios (`backend/app/auth.py`, `backend/app/contrasenas.py`).
- **Panel operativo web (`ARGOS Glass`):** estación de revisión humana, inspección interactiva del agente de visión en memoria, biblioteca de evidencias verificadas, monitoreo, reportes con exportación CSV y administración de cuentas (`frontend/argos-glass/`).

### 1.3 Fuera del alcance / Pendiente para despliegue físico
Para mantener rigor y transparencia técnica, los siguientes puntos no forman parte de la versión actual (*alpha*):
- **Captura física en hardware real:** lectura por puerto serial USB del microcontrolador ESP32 y captura RTSP desde cámara IP física (hoy representadas mediante el contrato de referencia `agente/simulador.py`).
- **Sanción automatizada o integración externa:** ARGOS no emite papeletas administrativas automáticas ni consulta padrones externos (SUNARP/MTC); opera de forma autónoma sin depender de internet.
- **Telemetría continua de aforo vehicular:** las curvas horarias agregadas de referencia en Dashboard/Reportes y la vista de cámara en vivo del módulo de demostración aún no reciben flujo continuo del agente físico.
- **Purga automatizada por retención:** queda por definir normativamente el plazo exacto de conservación y borrado programado de evidencias bajo la **Ley N.° 29733**.

---

## 2. Funcionalidades del Sistema

### 2.1 Módulos funcionales

| Módulo | Funcionalidades principales | Archivos clave |
| :--- | :--- | :--- |
| **Captura y Evidencia** | Generación de UUID en origen, persistencia previa de fotografía + `.json` local, cálculo SHA-256, modo `--foto` con imágenes reales y modo `--reenviar` ante cortes de red. | `agente/simulador.py` |
| **Agente de Visión Vial** | Diagnóstico de iluminación/contraluz/nitidez, selección dinámica de herramientas OpenCV/YOLO/OCR (`max_steps = 4`), autocrítica multi-vehículo, calibración con memoria histórica e inspección en memoria (`/detectar`). | `vision/agente.py`, `vision/herramientas.py`, `vision/memoria.py`, `vision/servicio.py` |
| **API y Reglas de Negocio** | Recálculo D1, cola con reserva atómica (`SKIP LOCKED`), priorización D2, máquina de estados, entrega de fotografías con verificación SHA-256 al vuelo (`409` si fue alterada, `410` si falta) y proxy autenticado de visión. | `backend/app/routers/eventos.py`, `backend/app/routers/vision.py`, `backend/app/estados.py` |
| **Identidad y Auditoría** | Login con correo/contraseña Argon2id, cambio obligatorio de clave temporal, cierre automático por inactividad (30 min) o jornada (8 h), gestión de cuentas/roles y CLI de emergencia/claves. | `backend/app/auth.py`, `backend/app/routers/auth.py`, `backend/app/routers/usuarios.py`, `backend/app/cuentas.py`, `backend/app/claves.py` |
| **Panel Operativo (`ARGOS Glass`)** | Cola priorizada, expediente con traza deliberativa del agente y línea de tiempo de auditoría, emisión de dictámenes (`Confirmar`, `Corregir`, `Descartar`, `Marcar no verificable`), prueba de placas en RAM, modo claro/oscuro y exportación CSV. | `frontend/argos-glass/src/App.tsx`, `pages.tsx`, `vision.tsx`, `usuarios.tsx`, `api.ts` |
| **Operación y Respaldo** | Orquestación en Docker Compose con *healthchecks*, sincronización unificada SemVer y volcado verificable (`pg_dump` + `tar.gz` de evidencias + `SHA256SUMS`). | `docker-compose.yml`, `scripts/version.sh`, `scripts/respaldo.sh` |

### 2.2 Segregación de roles y permisos

| Actor | Tipo y credencial | Facultades permitidas | Restricciones duras en código |
| :--- | :--- | :--- | :--- |
| `ADMINISTRADOR` | Usuario · Sesión `HttpOnly` | Revisión y dictamen de eventos, apertura/cierre de sesiones de captura, gestión completa de usuarios y consulta de memoria del agente. | No puede desactivarse ni quitarse el rol si es el único administrador activo (`usuarios.py:108-114`). |
| `REVISOR` | Usuario · Sesión `HttpOnly` | Consulta de eventos, evidencias verificadas, reportes, prueba de visión y emisión de dictámenes vinculantes. | Sin acceso a gestión de usuarios ni configuración de jornadas. |
| `OPERADOR` | Usuario · Sesión `HttpOnly` | Apertura/cierre de jornadas calibradas y consulta de eventos/dispositivos en modo solo lectura. | Bloqueado (`403`) para emitir dictámenes (`eventos.py:196`). |
| `servicio:agente` | Servicio · `X-Api-Key` (`OPERADOR`) | Abrir sesiones de captura y registrar nuevos eventos (`POST /api/eventos`). | Bloqueado (`tipo="usuario"`) para leer eventos del panel o emitir dictámenes. |
| `servicio:vision` | Servicio · `X-Api-Key` (`VALIDACION_IA`) | Reclamar eventos en `GET /api/cola`, consultar `GET /api/vision/memoria` y publicar resultados en `POST /api/eventos/{id}/analisis`. | Montaje de evidencias en solo lectura (`:ro`); prohibido confirmar o descartar infracciones. |

---

## 3. Arquitectura General y Topología

### 3.1 Topología de despliegue

El agente de captura se ejecuta directamente en el sistema anfitrión para disponer de acceso de baja latencia al puerto USB serial del ESP32 y a la cámara RTSP, mientras que los cuatro servicios centrales corren aislados en Docker Compose. El contenedor `vision` no publica ningún puerto al host: solo es alcanzable por `backend` dentro de la red interna.

```mermaid
flowchart LR
    subgraph Host["Estación Local en Punto de Control (Host)"]
        AG["Agente de Captura (ESP32 + RTSP / simulador.py)"]
        EV[("data/evidencias (Archivos + SHA-256)")]
    end

    subgraph Docker["Red Interna Docker Compose"]
        FE["frontend (nginx + React :8080)"]
        BE["backend (FastAPI :8000)"]
        VI["vision (AgenteVisionVial :8001 interno)"]
        DB[("db (PostgreSQL 16 :5432)")]
    end

    REV["Revisor / Operador (Navegador)"] -- "Cookie HttpOnly (:8080)" --> FE
    FE -- "Proxy /api/" --> BE
    AG -- "1. Escribe foto + sidecar" --> EV
    AG -- "2. POST /api/eventos (X-Api-Key)" --> BE
    BE -- "SQL transaccional" --> DB
    BE -- "Proxy autenticado /detectar y /salud" --> VI
    VI -- "GET /api/cola + /memoria y POST /analisis (X-Api-Key)" --> BE
    EV -. "Montaje solo lectura (:ro)" .-> BE
    EV -. "Montaje solo lectura (:ro)" .-> VI
```

### 3.2 Modelo de datos relacional

```mermaid
erDiagram
    USUARIOS ||--o{ SESIONES : "opera"
    USUARIOS ||--o{ REVISIONES : "dictamina"
    USUARIOS ||--o{ SESIONES_ACCESO : "autentica"
    SESIONES ||--o{ EVENTOS : "agrupa"
    EVENTOS ||--|{ EVIDENCIAS : "respalda"
    EVENTOS ||--o{ ANALISIS : "evalua"
    EVENTOS ||--o{ REVISIONES : "resuelve"
    EVENTOS ||--o{ AUDITORIA : "registra"

    USUARIOS {
        int id PK
        text email_canonico UK
        rol_usuario rol
        text contrasena_hash
        boolean debe_cambiar_contrasena
        boolean activo
    }
    SESIONES {
        int id PK
        text ubicacion
        numeric distancia_m
        numeric limite_kmh
        numeric incertidumbre_kmh
    }
    EVENTOS {
        uuid id PK
        int sesion_id FK
        bigint t1_us
        bigint t2_us
        numeric velocidad_kmh
        estado_evento estado
        timestamptz reservado_hasta
    }
    EVIDENCIAS {
        int id PK
        uuid evento_id FK
        tipo_evidencia tipo
        text ruta
        char64 sha256
    }
    ANALISIS {
        int id PK
        uuid evento_id FK
        int intento
        text placa_candidata
        numeric confianza
        numeric puntaje_utilidad
        text diagnostico
        jsonb escena
        jsonb pasos
    }
    REVISIONES {
        int id PK
        uuid evento_id FK
        int revisor_id FK
        decision_revision decision
        text placa_final
        text comentario
    }
    AUDITORIA {
        bigint id PK
        uuid evento_id FK
        text accion
        estado_evento estado_anterior
        estado_evento estado_nuevo
        text actor
        jsonb detalle
    }
```

### 3.3 Máquina de estados de un evento

Sincronizada estrictamente entre el tipo `estado_evento` de PostgreSQL (`db/init/01_esquema.sql:7-15`) y `TRANSICIONES` (`backend/app/estados.py:10-18`):

```mermaid
stateDiagram-v2
    [*] --> EVIDENCIA_GUARDADA: POST /api/eventos (D1 válido + SHA-256 OK)
    EVIDENCIA_GUARDADA --> EN_COLA: Medición plausible
    EVIDENCIA_GUARDADA --> INCIERTO: Velocidad fuera de rango o corte anómalo
    EN_COLA --> ANALIZADO: Agente propone lectura sin conflicto
    EN_COLA --> INCIERTO: Fallo irrecuperable, ambigüedad multi-placa o 3 intentos fallidos
    ANALIZADO --> EN_REVISION: Cálculo de prioridad D2
    ANALIZADO --> INCIERTO: Anomalía reportada
    EN_REVISION --> CONFIRMADO: Dictamen humano CONFIRMAR (con placa válida)
    EN_REVISION --> DESCARTADO: Dictamen humano DESCARTAR
    EN_REVISION --> INCIERTO: Dictamen humano MARCAR_INCIERTO
    INCIERTO --> EN_REVISION: Reapertura a cola de revisión
    INCIERTO --> CONFIRMADO: Dictamen humano CONFIRMAR (escribiendo placa_final)
    INCIERTO --> DESCARTADO: Dictamen humano DESCARTAR
    CONFIRMADO --> [*]
    DESCARTADO --> [*]
```

---

## 4. Modelo de Agente Inteligente: PEAS y Entorno

En la taxonomía clásica de Inteligencia Artificial (Russell & Norvig), el núcleo de visión de ARGOS se define como un **Agente Basado en Modelo y en Utilidad con Supervisión Humana (*Model-Based, Utility-Based Agent with Human-in-the-Loop*)** operando dentro de un esquema cooperativo de tres actores (agente reactivo de captura, agente deliberativo de visión y revisor humano) coordinados sobre una pizarra transaccional (PostgreSQL).

### 4.1 Matriz PEAS

| Componente | Especificación en ARGOS | Implementación |
| :--- | :--- | :--- |
| **P — Performance** *(Rendimiento)* | 1. Concordancia exacta entre `placa_candidata` y `placa_final` validada por humanos.<br>2. Calibración empírica de incertidumbre y desvío seguro a `INCIERTO` ante escenas ambiguas.<br>3. Maximización de utilidad en el ordenamiento de la cola (`puntaje_utilidad` D2).<br>4. Eficiencia computacional: corte temprano en 1 paso (~2 s en CPU) para capturas claras y presupuesto máximo de 4 pasos en capturas degradadas.<br>5. Integridad probatoria absoluta (100 % verificación SHA-256 y traza auditable). | `eventos.py:150-182`, `vision.py:15-52`, `agente.py:424-565` |
| **E — Environment** *(Entorno)* | **Físico:** vía urbana con vehículos a velocidades variables, cambios de iluminación (día, penumbra, noche, contraluz), desenfoque por velocidad, inclinación óptica y aparición ocasional de múltiples vehículos simultáneos.<br>**Digital/Legal:** estación local sin internet, evidencias montadas en solo lectura (`:ro`) y cumplimiento de la **Ley N.° 29733**. | `docker-compose.yml:33-68`, `sesiones.py:11-26` |
| **A — Actuators** *(Actuadores)* | **Perceptuales internos (RAM):** detección multiescala (`800/1120 px`), recuperación nocturna (`Gamma + CLAHE`), compensación de contraluz, rectificación de inclinación (*deskew*), realce de nitidez (*unsharp*) y cambio a fotograma secundario.<br>**Externos:** registro de análisis, diagnóstico y traza (`POST /api/eventos/{id}/analisis`), actualización de memorias y renderizado explicable (`TrazaAgente`) hacia el revisor. | `herramientas.py:78-194`, `agente.py:259-302`, `servicio.py:103-189`, `vision.tsx:120-176` |
| **S — Sensors** *(Sensores)* | **Campo (D1):** tiempos de corte $t_1, t_2$ ($\mu\text{s}$), fotogramas RGB y parámetros calibrados de la sesión.<br>**Escena:** luminancia media, rango dinámico P95–P5, fracciones oscuras/saturadas, nitidez por varianza del Laplaciano y geometría de cajas YOLOv11s.<br>**Estado y retroalimentación:** cola reservada (`GET /api/cola`), diagnóstico de intentos previos y dictámenes humanos (`GET /api/vision/memoria`). | `herramientas.py:30-75`, `eventos.py:113-155`, `memoria.py:38-181` |

### 4.2 Propiedades formales del entorno de tareas
1. **Parcialmente observable:** oclusiones, reflejos, barro o desenfoque impiden observar siempre el estado real completo de la placa desde un solo fotograma crudo.
2. **Estocástico en campo / Determinista en cómputo:** el tránsito y el clima son estocásticos, pero sobre una evidencia sellada con SHA-256 la ejecución del agente y las transiciones del sistema son deterministas.
3. **Secuencial:** mediante `MemoriaCortoPlazo` y `MemoriaLargoPlazo`, los episodios recientes de la sesión y las revisiones históricas condicionan la planificación y calibración de los eventos siguientes.
4. **Semidinámico:** la evidencia capturada es inmutable, pero la cola priorizada y las reservas de trabajo evolucionan con el tiempo.
5. **Continuo en origen → Discretizado:** señales físicas continuas ($\mu\text{s}$, $\text{km/h}$, luminancia) se transforman en diagnósticos y estados discretos auditables.
6. **Cooperativo Humano-IA:** fronteras estrictas de autoridad donde ningún actor de software puede invadir el estado final reservado a la persona.

---

## 5. Patrones de Arquitectura Agéntica Implementados

A continuación se documenta cómo ARGOS materializa los cinco patrones arquitectónicos evaluados, detallando su alcance exacto y sus referencias en código.

### 5.1 Patrón Deliberativo Perceptual (Inspirado en *ReAct*: `Observar → Diagnosticar → Actuar → Re-observar`)

> **Nota de diseño:** Para garantizar operación 100 % offline en CPU, latencia acotada (~2–4 s) y ausencia total de alucinaciones sobre placas probatorias, ARGOS implementa un **controlador deliberativo neuro-simbólico** (redes neuronales `YOLOv11s` + `RapidOCR` gobernadas por un planificador simbólico sobre métricas físicas de imagen), en lugar de un LLM generativo abierto.

- **Bucle iterativo acotado (`MAX_PASOS = 4`):** En `AgenteVisionVial.analizar_bytes` (`vision/agente.py:384-519`), el agente perfila primero la escena con `diagnosticar_escena`, construye un plan inicial y evalúa la salida tras cada herramienta ejecutada.
- **Corte temprano (*Early-Exit*):** Si el Paso 1 localiza una única placa con formato peruano SIIV válido (`^[A-Z0-9]{3}-\d{3}$`) y confianza $\ge 0.78$, el bucle finaliza de inmediato sin consumir más CPU (`vision/agente.py:488-496`).
- **Replanificación reactiva según observación intermedia:**
  - **Caso A (caja localizada, lectura débil o inválida):** el agente observa que YOLOv11s ya encontró la región de la placa y **evita repetir YOLO sobre toda la imagen**; en su lugar invoca el actuador fino `_restaurar_recorte` (`enderezar + realzar_nitidez + CLAHE` en ~30–120 ms, `vision/agente.py:259-302`, `498-519`).
  - **Caso B (0 cajas localizadas):** descarta restaurar recortes inexistentes y ejecuta el siguiente actuador de cuadro completo del plan (`recuperacion_baja_luz`, `compensacion_contraluz` o `yolo_multiescala(1120px)`) o salta al segundo fotograma del evento en `analizar_archivos` (`vision/agente.py:317-374`).

```mermaid
sequenceDiagram
    autonumber
    participant S as Monitor Escena (herramientas.py)
    participant P as Planificador + Memoria (agente.py)
    participant T as Actuadores Perceptuales (YOLO / OpenCV / OCR)
    participant C as Módulo Crítico (Autocrítica)

    S->>P: PerfilEscena (luminancia, contraste, nitidez, luz)
    P->>P: Consulta MemoriaCortoPlazo(sesion_id) y construye plan (máx. 4 pasos)
    loop Mientras pasos < 4 y sin lectura confiable
        P->>T: Ejecuta herramienta seleccionada (ej. recuperacion_baja_luz o estandar_800)
        T-->>P: Hipótesis (cajas, placa, conf_yolo, conf_ocr)
        alt Caja hallada pero OCR débil/parcial
            P->>T: Replanificación reactiva -> restaurar_roi (deskew + nitidez + CLAHE)
            T-->>P: Hipótesis restaurada
        end
    end
    P->>C: Todas las hipótesis recolectadas + traza de pasos
    C->>C: Verifica ambigüedad multi-vehículo, consenso y MemoriaLargoPlazo
    C-->>P: ResultadoDeteccion (placa, confianza calibrada, diagnóstico, pasos)
```

---

### 5.2 Memoria Agéntica (*Short-Term & Long-Term Memory*)

ARGOS separa explícitamente la memoria contextual efímera de la sesión respecto al conocimiento persistente validado en PostgreSQL (`vision/memoria.py` y `backend/app/routers/vision.py`):

```mermaid
flowchart LR
    subgraph CortoPlazo["Memoria de Corto Plazo (RAM en vision/memoria.py)"]
        MCP["Ventana deslizante por sesion_id (12 episodios · TTL 30 min)"]
        REG["Régimen lumínico dominante y herramienta eficaz"]
        MCP --> REG
    end

    subgraph LargoPlazo["Memoria de Largo Plazo (PostgreSQL + caché 30 s)"]
        SQL[("Tablas analisis + revisiones (dictámenes reales)")]
        CAL["Suavizado Bayesiano Beta(8,1) global y por condición de luz"]
        SQL -- "GET /api/vision/memoria" --> CAL
    end

    REG -- "Adapta Paso 1 del Planificador" --> AG["AgenteVisionVial"]
    CAL -- "Autocalibra confianza final" --> AG
    AG -- "Registra nuevo episodio" --> MCP
```

1. **Memoria de Corto Plazo (`MemoriaCortoPlazo`, `vision/memoria.py:38-127`):**
   - Almacena los últimos 12 episodios de cada `sesion_id` con expiración de inactividad de 30 min.
   - Si $\ge 60\%$ de las capturas recientes de la sesión presentan condición `NOCTURNA` o `BAJA_LUZ` (o una herramienta de rescate resolvió $\ge 2$ casos seguidos), `_planificar_cuadro` (`vision/agente.py:306-352`) adelanta automáticamente esa estrategia al inicio del plan para los vehículos siguientes.
2. **Memoria de Largo Plazo (`MemoriaLargoPlazo`, `vision/memoria.py:130-181` y `backend/app/routers/vision.py:15-52`):**
   - Cruza en SQL las propuestas reales del agente (`modelo_version NOT LIKE 'simulador%'`) contra la decisión final emitida por los revisores humanos en `revisiones` (`CONFIRMAR` sin cambio de placa vs. corrección/descarte), desglosado por `condicion_luz`.
   - Aplica un estimador Bayesiano suavizado $\frac{\text{aciertos} + 8}{\text{revisados} + 9}$ para ajustar la confianza reportada según su desempeño empírico real en campo, evitando sobreconfianza sistemática.

---

### 5.3 Arquitectura Cognitiva (Planificación + Ejecución + Autocrítica)

A diferencia de un detector pasivo que devuelve siempre la caja de mayor puntaje, `AgenteVisionVial` separa la generación de hipótesis de un **Módulo Crítico de Autocrítica** (`vision/agente.py:521-634`):

1. **Planificación explícita antes de inferir:** `_planificar_cuadro` selecciona el orden de actuadores combinando sensores de escena (`PerfilEscena`), memoria de sesión e historial de fallos previos del evento (`ultimo_diagnostico`).
2. **Autocrítica espacial (detección de conflicto multi-vehículo):** agrupa las hipótesis por solapamiento geométrico ($\text{IoU} < 0.30$ = vehículos distintos en escena, `vision/agente.py:546-597`). Si existen **dos o más placas legibles distintas en el mismo fotograma**, el crítico bloquea la aprobación silenciosa, levanta `ambiguo = True` con diagnóstico `AMBIGUEDAD_MULTIPLES_PLACAS` y fuerza en el backend la derivación a `INCIERTO` detallando las placas en conflicto.
3. **Autocrítica de consenso entre herramientas:** si múltiples pasadas sobre el mismo vehículo discrepan en algún carácter SIIV (p. ej., `A1B-238` vs. `A1B-230`), modera la confianza ($\times 0.86$) y deja constancia explícita en `pasos`; si coinciden, aplica un bono acotado de consenso (`vision/agente.py:600-608`).

---

### 5.4 Self-Healing / Autorreparación (Ciclo *MAPE-K*)

El ciclo **Monitor → Analyze → Plan → Execute → Knowledge** opera coordinadamente entre `vision/`, `agente/` y `backend/`:

| Fase MAPE-K | Implementación en ARGOS | Evidencia en código |
| :--- | :--- | :--- |
| **Monitor** *(Monitorear)* | Sensores de imagen (`luminancia`, `nitidez`, `contraste`), verificación de salud HTTP (`/salud`, `/api/salud`), control de *lease* `reservado_hasta` en cola y detección de fallos de red/I/O. | `herramientas.py:30-75`, `eventos.py:116-135`, `servicio.py:191-260` |
| **Analyze** *(Analizar)* | Clasificación tipificada de la causa del fallo: `ARCHIVO_CORRUPTO`, `AMBIGUEDAD_MULTIPLES_PLACAS`, `PLACA_ILEGIBLE`, `SIN_PLACA_NOCTURNA`, `SIN_PLACA_CONTRALUZ`, `SIN_PLACA_DESENFOQUE`, diferenciando fallos definitivos (`irrecuperable = True`) de fallos recuperables. | `agente.py:390-405`, `521-544`, `eventos.py:194-213` |
| **Plan** *(Planificar)* | Si el intento 1 falló con `SIN_PLACA`, el intento 2 recibe `intentos_previos = 1` y `ultimo_diagnostico` desde `/api/cola` y cambia de plan hacia búsqueda multiescala (`1120 px`, umbral sensible) + recuperación fotométrica + evaluación de fotograma secundario. Si es `irrecuperable`, corta de inmediato sin repetir inferencias estériles. | `agente.py:318-352`, `eventos.py:194-213` |
| **Execute** *(Ejecutar)* | Ejecución atómica de actuadores en RAM, *rollback* automático de transacciones SQL ante error, reenvío idempotente de *sidecars* `.json` (`--reenviar`), expiración automática de reservas huérfanas tras 60 s y *backoff* exponencial con *jitter* ante caídas de red. | `db.py:18-24`, `simulador.py:88-100`, `162-167`, `servicio.py:210-238` |
| **Knowledge** *(Conocimiento)* | Persistencia estructurada de cada intento (`diagnostico`, `escena`, `pasos`) en PostgreSQL (`analisis` y `auditoria`), reutilizada tanto para el siguiente reintento como para la calibración supervisada de largo plazo. | `04_agente_vision.sql:6-12`, `eventos.py:178-185` |

---

### 5.5 Arquitectura Agéntica Determinista y *Guardrails*

Todo el comportamiento agéntico está confinado dentro de barreras deterministas verificables en código (nunca dependientes de un *prompt*):

1. **Contratos de datos estrictos:** Validación de tipos, rangos físicos, expresiones regulares SHA-256/placas y orden temporal de barreras (`t2_us > t1_us`) mediante modelos `Pydantic` (`backend/app/esquemas.py:8-76`), tipos espejo en TypeScript (`frontend/argos-glass/src/api.ts`) y restricciones `CHECK` / `ENUM` en PostgreSQL (`db/init/01_esquema.sql:7-91`).
2. **Control de flujo por FSM bloqueante:** Ningún endpoint modifica `eventos.estado` fuera de `cambiar_estado()`, que adquiere bloqueo `SELECT ... FOR UPDATE`, valida `TRANSICIONES` y rechaza saltos ilegales o cambios sobre estados finales con `HTTP 409` (`backend/app/estados.py:10-35`).
3. **Políticas de seguridad, integridad y *Human-in-the-Loop*:**
   - **Autoridad humana ineludible:** `servicio:vision` solo puede mover eventos a `ANALIZADO → EN_REVISION` o `INCIERTO`; alcanzar `CONFIRMADO` o `DESCARTADO` exige sesión humana con rol `REVISOR` o `ADMINISTRADOR` y una placa con formato válido (`backend/app/routers/eventos.py:224-250`).
   - **Inmutabilidad de evidencias:** `data/evidencias/` se monta como `:ro` en `backend` y `vision`; las rutas se confinan con `Path.is_relative_to` y el SHA-256 se recalcula al registrar y en cada lectura (`backend/app/routers/eventos.py:23-35`, `54-60`, `295-308`).
   - **Defensa de sesión y origen:** contraseñas con Argon2id y hash señuelo contra ataques de tiempo (`backend/app/contrasenas.py:15-50`), verificación CSRF de encabezado `Origin` (`backend/app/auth.py:107-114`) e invalidación inmediata de sesiones al cambiar rol o desactivar cuentas (`backend/app/routers/usuarios.py:120-123`).
4. **Trazabilidad e idempotencia:**
   - **Inferencia reproducible:** `YOLOv11s` y `RapidOCR` operan sin muestreo aleatorio; cada análisis almacena `modelo_version`, `diagnostico`, métricas de `escena` y la secuencia exacta de `pasos` con su duración en milisegundos.
   - **Idempotencia de ingesta y concurrencia:** reenviar el mismo `UUID` desde el agente devuelve el evento existente (`200 OK`) sin duplicar filas (`eventos.py:44-53`, `80-89`), y `GET /api/cola` usa `FOR UPDATE OF e SKIP LOCKED` (`eventos.py:116-135`).
   - **Auditoría *append-only*:** el *trigger* `trg_auditoria_inmutable` aborta a nivel de motor PostgreSQL cualquier intento de `UPDATE` o `DELETE` sobre `auditoria` (`db/init/01_esquema.sql:106-113`).

---

## 6. Documentación Relacionada

- Detalle operativo del motor de visión y pruebas locales: [`docs/vision.md`](vision.md)
- Política SemVer, ramas y flujo de publicación: [`docs/versionado.md`](versionado.md)
- Contrato de arquitectura y privacidad del panel web: [`frontend/argos-glass/AGENTS.md`](../frontend/argos-glass/AGENTS.md)
- Puesta en marcha rápida y comandos de administración: [`README.md`](../README.md)
