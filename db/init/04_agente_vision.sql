-- ARGOS · Agente Inteligente de Visión Vial (1.0.0-alpha): traza deliberativa, diagnóstico de escena y reserva de cola.
-- Idempotente: en una base nueva corre tras 03_contrasenas.sql; en una existente se aplica sin perder datos con:
--   docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' < db/init/04_agente_vision.sql

-- Trazabilidad explicable de cada intento del agente (sensores de escena, pasos deliberativos y diagnóstico)
ALTER TABLE analisis ADD COLUMN IF NOT EXISTS diagnostico TEXT;
ALTER TABLE analisis ADD COLUMN IF NOT EXISTS escena      JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE analisis ADD COLUMN IF NOT EXISTS pasos       JSONB NOT NULL DEFAULT '[]'::jsonb;

-- Reserva temporal (lease) para reclamo atómico con FOR UPDATE SKIP LOCKED en GET /api/cola
ALTER TABLE eventos ADD COLUMN IF NOT EXISTS reservado_hasta TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_eventos_cola_reserva ON eventos(creado_en) WHERE estado = 'EN_COLA';
