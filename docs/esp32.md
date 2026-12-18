# Integración del Circuito ESP32 + Barreras Láser (Firmware v0.2)

Guía operativa del servicio serial [`agente/esp32.py`](../agente/esp32.py) y su enlace con la cámara (`agente/camara.py`), el backend (`/api/esp32/*`, `/api/eventos`) y el panel web `ARGOS Glass`.

---

## 1. Requisitos previos en Ubuntu

- `pyserial` instalado en el host (`sudo apt install python3-serial` o `pip install pyserial`).
- Permiso de acceso al puerto USB serial (`/dev/ttyUSB*` o `/dev/ttyACM*`):
  ```bash
  sudo usermod -aG dialout "$USER"
  # Cerrar y volver a abrir sesión para que tome efecto el grupo dialout
  ```
- Clave de servicio `ARGOS_CLAVE_AGENTE` configurada en `.env`.

---

## 2. Arranque en maqueta y en campo

Con los contenedores Docker arriba y (opcionalmente) `scrcpy` + `agente/camara.py` corriendo en otras terminales:

### Listar puertos detectados
```bash
python3 agente/esp32.py --listar-puertos
```

### Modo maqueta (`D = 0.20 m`, límite `1 km/h` para capturar bien en maqueta)
> En campo el backend mantiene `VELOCIDAD_MIN = 5.0 km/h`; en sesiones de maqueta (`limite_kmh < 5`) ajusta automáticamente el mínimo al límite configurado de la sesión, permitiendo que cruces desde `1.1 km/h` entren directo a `EN_COLA → vision → EN_REVISION`. Si deseas disparar desde `> 1.0 km/h` exactos, añade `--incertidumbre 0`.

```bash
python3 agente/esp32.py --modo maqueta
```

> **Tip para validación de placas en maqueta:** el agente de visión incluye respaldo `DBNet+OCR` (`RECUPERADO_OCR_ESCENA`) para carritos a escala. Para poder **Confirmar** el dictamen humano en *Revisión de placas*, usa una placa impresa con los **6 caracteres** del formato peruano SIIV (`ABC-123`). Los eventos nuevos aparecen inmediatamente arriba en *Monitoreo*, *Dashboard*, *Eventos Detectados* y *Evidencias*. Ver también [`docs/camara.md`](camara.md).

### Modo campo (`D = 3.0 m`, `VMIN = 5 km/h`, `DBG = 0`)
```bash
python3 agente/esp32.py --modo campo --limite 40 --incertidumbre 1.0
```

### Usar la configuración actual del ESP32 sin sobreescribirla
```bash
python3 agente/esp32.py
```

---

## 3. Cómo trabaja el pipeline con firmware `v0.2`

1. **Lectura serial desacoplada (115200 baudios):** un hilo dedicado lee líneas del ESP32 y registra `time.monotonic()` al instante, sin bloquearse por llamadas HTTP.
2. **Protocolo soportado:**
   - `INFO,ARGOS_FW,0.2` · `INFO,CONFIG,D=...,VMIN=...,VMAX=...,LIM=...,INC=...,DBG=...`
   - `INFO,LISTO,...` · `INFO,ADVERTENCIA,...` · `INFO,RECUPERADO`
   - `FALLA,B1|B2|B1+B2` (actualiza alerta en vivo en *Monitoreo* y *Dispositivos*)
   - `EV,id,estado,t1_us,t2_us,dt_us,v_kmh,dur1_us,dur2_us`
   - `DBG,id,v_entrada,v_salida,dif_%,L1_cm,L2_cm,exceso`
   - `CUT2,t2_us` *(soporte automático listo para futura versión v0.3 del firmware)*
3. **Instante del corte de barrera 2 (`T`):**
   - Si el firmware emite `CUT2,<t2_us>`, usa su marca `time.monotonic()` exacta (`fuente_tiempo="cut2"`).
   - Con firmware `v0.2`, estima el corte como `t_llegada_EV - (dur2_us / 1_000_000)` (`fuente_tiempo="dur2"`).
4. **Desborde de `micros()` a 32 bits (~71.5 min):** si `t2_us <= t1_us` por *wrap-around*, el agente desenvuelve `t2_us = t1_us + dt_us` preservando el `dt_us` exacto para `CHECK (t2_us > t1_us)` en PostgreSQL.
5. **Filtro D1 y privacidad:**
   - `OK` bajo el límite, `REVERSO`, `INCOMPLETO` y `FUERA_RANGO`: van **solo a telemetría en memoria** (`POST /api/esp32/lectura`) para el velocímetro e historial en vivo (no generan fotos ni filas en BD).
   - `OK` sobre `límite + incertidumbre` (y `INCIERTO` según `ESP32_ENVIAR_INCIERTO`, por defecto `solo_exceso`):
     1. Pide 5 cuadros 1080p a `POST http://127.0.0.1:8090/capturar` (`agente/camara.py`).
     2. Guarda el sidecar `.json` en `data/evidencias/YYYY-MM-DD/` y llama a `POST /api/eventos` (con reenvío automático cada 15 s si el backend estuvo caído).
     3. Si la cámara no está disponible (`503`/desconectada), guarda un aviso en `data/evidencias/sin_evidencia/` y **continúa midiendo sin detenerse**.

---

## 4. Variables en `.env`

| Variable | Defecto | Descripción |
| --- | --- | --- |
| `ESP32_PUERTO` | *(vacío)* | Puerto explícito (ej. `/dev/ttyUSB0`). Vacío = auto-detección. |
| `ESP32_BAUDIOS` | `115200` | Velocidad serial del ESP32. |
| `ESP32_ENVIAR_INCIERTO` | `solo_exceso` | Política ante `INCIERTO` (corte múltiple): `solo_exceso`, `siempre` o `nunca`. |
| `ESP32_UBICACION` | `Av. Pacífico, UPIS Belén` | Ubicación usada al abrir sesión sincronizada con la calibración del ESP32. |
