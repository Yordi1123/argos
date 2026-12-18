# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

ARGOS is an experimental speed-enforcement prototype (UNS, Ingeniería de Software II, 2026-II): two laser barriers + an ESP32 measure speed, a camera captures evidence, a vision module proposes a candidate plate, and **a human reviewer always makes the final decision**. All code, identifiers, DB columns, API paths and messages are in Spanish — keep new code consistent with that.

## Commands

Full stack (Docker Compose: `db`, `backend`, `vision`, `frontend`):

```bash
docker compose up -d --build        # requires POSTGRES_PASSWORD in .env; vision reads vision/modelos/yolov11s_placas.pt
docker compose ps
docker compose logs -f backend vision
```

- Panel: http://localhost:8080 · API docs (Swagger): http://localhost:8000/docs · health: `GET /api/salud`
- Setup: `cp .env.example .env` and set `POSTGRES_PASSWORD`. `.env` is git-ignored.
- `db/init/01_esquema.sql` only runs when the `pgdata` volume is first created. After schema changes: `docker compose down -v && docker compose up -d --build` (destroys data).

Exercise the pipeline without hardware (stdlib-only Python, runs on the host, not in Docker):

```bash
python3 agente/simulador.py --eventos 8 --analizar  # creates a session, synthetic PNGs, events, simulated vision results
python3 agente/simulador.py --foto <img|dir>        # real photos, analyzed by the vision service (don't add --analizar)
python3 agente/simulador.py --reenviar              # resend pending .json sidecars
python3 agente/simulador.py --sesion <id> --api http://localhost:8000
```

Operate with real hardware on the host (Ubuntu + `scrcpy` + `v4l2loopback` + ESP32 USB serial; see `docs/camara.md` and `docs/esp32.md`):

```bash
./scripts/camara.sh                                 # loads v4l2loopback (CelularARGOS), resolves /dev/videoN, starts scrcpy
python3 agente/camara.py                            # single V4L2 reader (1080p ~3s ring buffer + on-demand 640x360 preview + 127.0.0.1:8090)
python3 agente/camara.py --probar-captura --registrar-evento  # test 5-frame 1080p capture via 127.0.0.1:8090/capturar
python3 agente/esp32.py --modo maqueta              # D=0.20 m, LIM=1 km/h, INC=0.1, VMIN=0 (or --modo campo for D=3.0 m, VMIN=5)
python3 agente/esp32.py --listar-puertos            # list detected serial ports (/dev/ttyUSB*, /dev/ttyACM*)
```

Backup (needs `.env` and running `db`): `./scripts/respaldo.sh [dest]` → `respaldos/argos_<timestamp>/` with pg_dump, evidence tarball, `SHA256SUMS`.

Backend locally (outside Docker): `cd backend && pip install -r requirements.txt && DATABASE_URL=postgresql://... EVIDENCIAS_DIR=../data/evidencias uvicorn app.main:app --reload`.

Frontend (`frontend/argos-glass/`, React 19 + Vite 8 + TS 7, oxlint): `npm ci`, `npm run dev`, `npm run build`, `npm run lint` (must pass with 0 warnings).

Versioning (SemVer, one version for the whole system, currently `1.0.0-alpha.N`): `./scripts/version.sh` shows/checks versions, `./scripts/version.sh X.Y.Z[-alpha.N]` syncs `frontend/argos-glass/package.json` and `VERSION` in `backend/app/main.py`. Never bump by hand. Policy, Conventional Commits, branching and release steps: `docs/versionado.md`. Log user-visible changes under `## [Sin publicar]` in `CHANGELOG.md`.

There is no test suite in the repo (no pytest/vitest configured).

## Architecture

```
agente/esp32.py (host, USB serial v0.2) ──POST :8090/capturar──► agente/camara.py (host, V4L2 CelularARGOS)
        │ POST /api/eventos + /api/esp32/*                             │ writes 5 JPG 1080p + pushes 640x360 preview
        ▼                                                              ▼
backend (FastAPI :8000, mounts data/evidencias/:ro) ◄─────── data/evidencias/ ───────► vision (YOLOv11s + RapidOCR :8001)
        │ SQL                                      ▲
        ▼                                          │ /api/ (+ unbuffered /api/camara/stream)
   Postgres 16                             frontend (nginx :8080)
```

- Capture agents run **outside Docker** on the host (need USB serial for ESP32 and exclusive V4L2 access to `CelularARGOS`, never `/dev/video0` or `/dev/video1`).
  - `agente/camara.py` is the **single V4L2 reader** (`cv2.CAP_V4L2`, resolved via `/sys/class/video4linux/*/name`): keeps a ~3 s 1080p BGR circular buffer in RAM, pushes a single on-demand `640×360` JPEG stream to `POST /api/camara/ingesta` only while viewers > 0, and exposes `GET /salud` + `POST /capturar` strictly on `127.0.0.1:8090` to atomically save 5 frames (`t0, m1, p1, m2, p2`) with SHA-256 (`0644`).
  - `agente/esp32.py` runs independently of the camera (camera failures never stop serial reading): parses firmware `v0.2` (`EV`, `DBG`, `INFO`, `FALLA`, plus forward-compatible `CUT2`), handles 32-bit `micros()` wrap-around, estimates B2 cut time (`CUT2` or `t_EV - dur2_us`), applies D1, writes `.json` sidecars before `POST /api/eventos` (idempotent UUID), and sends live telemetry to `/api/esp32/{estado,lectura}`.
- The backend mounts evidence **read-only** and never modifies it. It verifies SHA-256 both at registration (422 on mismatch/missing file) and every time a file is served (`GET /api/evidencias/{id}/archivo` → 409 if tampered, 410 if gone). Paths are confined via `_ruta_segura` in `routers/eventos.py`.

### Backend (`backend/app/`)

- Raw SQL via `psycopg` 3 + `psycopg_pool` with `dict_row` — no ORM. `db.transaccion()` is the write context manager (commit/rollback); read-only endpoints use `pool.connection()` directly.
- **Every state change must go through `estados.cambiar_estado()`**, which locks the row (`FOR UPDATE`), validates against `TRANSICIONES`, updates, and writes an audit row. Other auditable actions call `db.auditar()`. The `auditoria` table has a trigger blocking UPDATE/DELETE — it is insert-only by design.
- Event lifecycle: `EVIDENCIA_GUARDADA → EN_COLA → ANALIZADO → EN_REVISION → CONFIRMADO | DESCARTADO`; any non-final state can go to `INCIERTO`, which returns to human review. `CONFIRMADO`/`DESCARTADO` are terminal. The `estado_evento` Postgres enum in `db/init/01_esquema.sql` must stay in sync with `TRANSICIONES`.
- Decision layers:
  - **D1** (agent): only sends measurements above `limite + incertidumbre`. The backend **recalculates** speed from the session's calibrated `distancia_m` and `t1_us/t2_us`, rejecting (422) below threshold or marking `INCIERTO` if implausible (outside `vel_min–200 km/h`, where `vel_min = max(0.2, min(5.0, limite_sesion))` so field keeps 5 km/h while scale-model sessions `< 5 km/h` work) or if the agent sent `motivo_incierto`.
  - **D2** (backend, `POST /api/eventos/{id}/analisis`): priority score `0.6·confianza + 0.4·margen`, halved if the plate doesn't match `FORMATO_PLACA`. It only orders the review queue (`GET /api/eventos` places pending states ahead of terminal `CONFIRMADO`/`DESCARTADO`, then sorts by `puntaje_utilidad DESC`); it never decides. After `MAX_INTENTOS_ANALISIS` (3) failed attempts (or `irrecuperable`/`ambiguo`) → `INCIERTO`. `GET /api/cola` uses `FOR UPDATE SKIP LOCKED` with a `90 s` lease (`reservado_hasta`).
  - **Human review** (`POST /api/eventos/{id}/revision`): only users with role `REVISOR` or `ADMINISTRADOR`; confirming requires valid `ABC-123` plate (`FORMATO_PLACA_REVISION`).
- **Live camera & ESP32 telemetry routers (`routers/camara.py`, `routers/esp32.py`)**: in-memory hubs (no DB writes for non-infringement traffic, Ley N.° 29733). `/api/camara/stream` enforces `CAMARA_MAX_ESPECTADORES` (default 2, `429` above limit) and revalidates user sessions in Postgres every 25 s via `auth.sesion_vigente()` without refreshing idle time. `nginx.conf` has a dedicated `location = /api/camara/stream` with `proxy_buffering off`.
- **Auth (`app/auth.py`)**: every endpoint except `/api/salud` and `/api/auth/{config,google}` declares `Depends(requiere(*roles, tipo=...))`, which returns an `Actor`. People log in with email + password (`POST /api/auth/ingresar`; Argon2id hashes in `usuarios.contrasena_hash` via `app/contrasenas.py`; same generic error whether or not the account exists; 5 failures → 15 min lock). Admins create accounts and get a one-time temporary password; `debe_cambiar_contrasena` makes `requiere()` return 403 until the user changes it via `POST /api/auth/contrasena`. Emergency/first admin: `python -m app.cuentas admin|restablecer|listar`. Google login (`POST /api/auth/google`) is kept as a future option: 503 without `GOOGLE_CLIENT_ID`, and the panel shows its button as "Próximamente". Users are matched by `email_canonico` (Gmail ignores dots/`+tag`). Both methods get a server-side session (`sesiones_acceso`, SHA-256 of the token) in an `HttpOnly`/`SameSite=Strict` cookie, 8 h max / 30 min idle. Requests with header `X-Argos-Sondeo: 1` (panel polling) don't refresh idle time. Services use `X-Api-Key` (`claves_servicio`, managed with `python -m app.claves`). **Identity always comes from the `Actor`, never from the request body** (no `revisor_id`/`operador_id`/`X-Actor`); audit `actor` is `actor.etiqueta` (email or `servicio:<name>`).
- When raising an `HTTPException` after writing audit rows (denied login, expired session), raise it **outside** `with transaccion()`, or the audit insert is rolled back.
- Role changes/deactivation close the user's sessions (`cerrar_sesiones_de`). The "at least one active admin" check locks the target plus all admins in one `ORDER BY id FOR UPDATE` query to avoid races and deadlocks.
- No users are seeded. At startup the backend only logs a warning if no active admin has a password; the first admin is created with `docker compose exec backend python -m app.cuentas admin <email> "<Name>"`.
- Schema changes for existing databases go in a new idempotent `db/init/NN_*.sql` (applied manually with `psql -f` on existing volumes; automatically on fresh ones).
- Config via `pydantic-settings` (`config.py`): `DATABASE_URL`, `EVIDENCIAS_DIR`, `CORS_ORIGENES`, `VISION_URL`, `CAMARA_MAX_ESPECTADORES`, `GOOGLE_CLIENT_ID`.
- **Vision service (`vision/`)**: separate container (Deliberative Agent `AgenteVisionVial` over YOLOv11s `vision/modelos/yolov11s_placas.pt` + RapidOCR DBNet/SVTR), stdlib HTTP server on `:8001` with **no published port**. A thread polls `GET /api/cola` with `ARGOS_CLAVE_VISION`, runs fast Laplacian sharpness triage on up to 5 frames (`t0 ± 2`, `MAX_PASOS_MULTIFOTO = 6`), executes adaptive perceptual tools (low-light, backlight, ROI restoration, 1120 px multiscale, and `exploracion_ocr_escena` DBNet+OCR at 1280 px as a zero-box fallback for scale models / atypical angles → `RECUPERADO_OCR_ESCENA`), checks multi-vehicle ambiguity, calibrates with short/long-term memory, and posts `/analisis`. The panel reaches it only through `/api/vision/{estado,detectar}` (session required; `detectar` is in-memory and never writes to disk). The Dockerfile swaps `opencv-python` (pulled by ultralytics) for the headless build; don't remove that step.
- A "sesión" is one field-capture day with its calibration (distance, limit, uncertainty, camera latency); events can only be registered into an open session.

### Frontend (`frontend/argos-glass/`)

**Read `frontend/argos-glass/AGENTS.md` before changing the frontend** — it is the team's tool-agnostic contract (architecture, backend contract, privacy, honesty of UI content, styling tokens, done-checklist, known debt). Key points:

- `src/api.ts` is the only place that calls `fetch`; `aEvento()`/`estadoUI()` adapt backend data to the UI model in `src/data.ts`. `REVISABLES` must match `backend/app/estados.py`.
- `App.tsx` owns all state (polls `GET /api/eventos` every 5 s, loads the selected event's detail, posts reviews) and passes a `Ctx` to `pages.tsx`. Lists default to newest-first (`occurredAt DESC`), while *Revisión de placas* selects from `raw` (backend D2 priority order). Navigation is a `Page` union state, not a router: landing → login → dashboard.
- `src/monitor.tsx` renders the live MJPEG stream (`/api/camara/stream`) and real 16-reading ESP32 histogram; `pages.tsx` polls `/api/camara/estado` and `/api/esp32/estado` with `{ sondeo: true }`.
- Business rules (speed, D2, valid transitions) are never duplicated client-side; the backend is the source of truth.
- The public landing never shows real events/evidence; event data is never stored in `localStorage`.

## Pending before pilot (from README)

Google OAuth setup (`GOOGLE_CLIENT_ID`), camera–sensor offset calibration (`CAMARA_DESFASE_MS` via red LED on GPIO 23) and optional `CUT2` (`v0.3`) firmware patch, rotate `.env` password and service API keys on the pilot laptop, define evidence retention period (Ley N.° 29733).
