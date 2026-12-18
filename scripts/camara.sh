#!/usr/bin/env bash
# ARGOS · Levanta el dispositivo virtual V4L2 (v4l2loopback) y scrcpy para la cámara del celular.
#
# Uso:
#   ./scripts/camara.sh                      # carga v4l2loopback si falta, resuelve /dev/videoN y lanza scrcpy
#   ./scripts/camara.sh --solo-modulo        # solo asegura v4l2loopback y muestra el /dev/videoN asignado
#   ./scripts/camara.sh --camera-id 5        # prueba otro sensor trasero del celular (0, 5, 6 o 7)
#   ./scripts/camara.sh --size 1920x1080 --fps 30
set -euo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

leer_env() {
  local clave="$1" defecto="$2" linea val
  if [[ -n "${!clave:-}" ]]; then
    printf '%s' "${!clave}"
    return
  fi
  if [[ -f "$RAIZ/.env" ]]; then
    linea="$(grep -E "^[[:space:]]*${clave}=" "$RAIZ/.env" | tail -n1 || true)"
    if [[ -n "$linea" ]]; then
      val="${linea#*=}"
      val="${val%\"}"
      val="${val#\"}"
      val="${val%\'}"
      val="${val#\'}"
      if [[ -n "$val" ]]; then
        printf '%s' "$val"
        return
      fi
    fi
  fi
  printf '%s' "$defecto"
}

ETIQUETA="$(leer_env CAMARA_ETIQUETA CelularARGOS)"
CAMARA_ID="$(leer_env CAMARA_ID_ANDROID 0)"
ANCHO="$(leer_env CAMARA_ANCHO 1920)"
ALTO="$(leer_env CAMARA_ALTO 1080)"
FPS="$(leer_env CAMARA_FPS 30)"
SIZE="${ANCHO}x${ALTO}"
SOLO_MODULO=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --etiqueta)    ETIQUETA="$2"; shift 2 ;;
    --camera-id)   CAMARA_ID="$2"; shift 2 ;;
    --size)        SIZE="$2"; shift 2 ;;
    --fps)         FPS="$2"; shift 2 ;;
    --solo-modulo) SOLO_MODULO=1; shift ;;
    -h|--help)
      sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "✗ Opción desconocida: $1" >&2
      exit 2
      ;;
  esac
done

buscar_dispositivo() {
  local nombre_archivo nodo nombre idx
  for nombre_archivo in /sys/class/video4linux/video*/name; do
    [[ -f "$nombre_archivo" ]] || continue
    nombre="$(tr -d '\r\n' < "$nombre_archivo")"
    if [[ "$nombre" == "$ETIQUETA" ]]; then
      nodo="$(basename "$(dirname "$nombre_archivo")")"
      idx="${nodo#video}"
      if [[ "$idx" == "0" || "$idx" == "1" ]]; then
        echo "✗ La etiqueta '$ETIQUETA' apunta a /dev/$nodo (reservado para webcam integrada). Abortando." >&2
        return 1
      fi
      printf '/dev/%s' "$nodo"
      return 0
    fi
  done
  return 1
}

DISPOSITIVO="$(buscar_dispositivo || true)"
if [[ -z "$DISPOSITIVO" ]]; then
  echo "→ No se encontró '$ETIQUETA' en /sys/class/video4linux. Cargando v4l2loopback…"
  sudo modprobe v4l2loopback exclusive_caps=1 card_label="$ETIQUETA"
  sleep 0.3
  DISPOSITIVO="$(buscar_dispositivo || true)"
fi

if [[ -z "$DISPOSITIVO" ]]; then
  echo "✗ No se encontró ningún dispositivo V4L2 con etiqueta '$ETIQUETA'." >&2
  echo "  Revisa con: v4l2-ctl --list-devices" >&2
  echo "  Si Secure Boot está activo en esta laptop, v4l2loopback puede requerir firma o desactivar Secure Boot." >&2
  exit 1
fi

echo "✓ Cámara virtual '$ETIQUETA' disponible en $DISPOSITIVO"
if command -v v4l2-ctl >/dev/null 2>&1; then
  v4l2-ctl --list-devices | grep -A2 -F "$ETIQUETA" || true
fi

if [[ "$SOLO_MODULO" -eq 1 ]]; then
  exit 0
fi

if ! command -v scrcpy >/dev/null 2>&1; then
  echo "✗ 'scrcpy' no está instalado o no está en PATH." >&2
  exit 1
fi

echo "→ Iniciando scrcpy (camera-id=$CAMARA_ID, size=$SIZE, fps=$FPS) → $DISPOSITIVO"
echo "  (Recuerda: solo agente/camara.py debe leer $DISPOSITIVO; no abras ffplay u otro lector a la vez.)"
exec scrcpy \
  --video-source=camera \
  --camera-id="$CAMARA_ID" \
  --camera-size="$SIZE" \
  --camera-fps="$FPS" \
  --no-audio \
  --no-playback \
  --v4l2-sink="$DISPOSITIVO"
