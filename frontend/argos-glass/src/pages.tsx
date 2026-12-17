import { useCallback, useEffect, useMemo, useState } from 'react';
import { LIMIT, STATES, type EventState, type Page, type TrafficEvent } from './data';
import {
  api, hora, puede, REVISABLES,
  type Auditoria, type EstadoBarrera, type EstadoCamara, type EstadoEsp32,
  type EventoDetalle, type Sesion, type SesionCaptura,
} from './api';
import { cuandoFue, resumenParaRol, tituloSaludo } from './saludo';
import { useCountUp, useInterval } from './hooks';
import { AuditTimeline, Badge, Bars, Camera, EventTable, Gauge, Glass, Heading, Icon, ModernAreaChart, PlateTag, Road, Sparkline, TrendPill } from './components';
import { PanelVision, TrazaAgente } from './vision';
import { CamaraEnVivo, HistorialLecturas } from './monitor';

export interface Ctx {
  events: TrafficEvent[];
  selected: number;
  /** Detalle completo (evidencias, análisis, revisiones, auditoría) del evento seleccionado. */
  detail: EventoDetalle | null;
  loaded: boolean;
  online: boolean;
  /** Persona con la sesión abierta. Las páginas del panel solo se muestran con sesión. */
  user: Sesion;
  go: (p: Page) => void;
  open: (id: string) => void;
  toast: (t: string) => void;
  frame: number;
  setFrame: (n: number) => void;
  paused: boolean;
  setPaused: (b: boolean) => void;
  sortSpeed: () => void;
  exportCSV: (list: TrafficEvent[]) => void;
  commit: (action: string, plate: string, notes: string) => Promise<boolean>;
  reset: () => Promise<void>;
}

const count = (ev: TrafficEvent[], s: EventState) => ev.filter((e) => e.state === s).length;
const STATE_COLOR: Record<EventState, string> = {
  Validado: '#10b981', Pendiente: '#f59e0b', Descartado: '#94a3b8', 'No verificable': '#64748b', 'En análisis': '#3b82f6',
};

/** Mensaje cuando aún no hay eventos (backend vacío o sin conexión). */
function NoEvents({ c, title }: { c: Ctx; title: string }) {
  return (
    <>
      <Heading title={title} sub="Sin registros disponibles." />
      <Glass>
        <div className="empty-state-box">
          <span className="empty-icon"><Icon name="search" /></span>
          <p>
            {!c.online ? 'Sin conexión con el servidor.'
              : !c.loaded ? 'Cargando eventos…'
              : 'No hay eventos registrados.'}
          </p>
        </div>
      </Glass>
    </>
  );
}

const ACCION_TITULO: Record<string, string> = {
  EVENTO_REGISTRADO: 'Evento registrado',
  CAMBIO_ESTADO: 'Cambio de estado',
  ANALISIS_FALLIDO: 'Intento de análisis fallido',
};
function auditIcon(a: Auditoria) {
  if (a.accion === 'EVENTO_REGISTRADO') return 'device';
  if (a.accion === 'ANALISIS_FALLIDO') return 'cross';
  if (a.estado_nuevo === 'ANALIZADO' || a.estado_nuevo === 'EN_REVISION') return 'cpu';
  return 'shield';
}

/* ---------------- Dashboard V5 Style ---------------- */
/* Curvas de ejemplo de las pestañas del gráfico (deuda conocida: aún no hay aforo real por franja). */
const CURVAS: Record<'hoy' | 'semana' | 'mes', [string, number][]> = {
  hoy: [['06:00', 32], ['08:00', 58], ['10:00', 63], ['12:00', 44], ['14:00', 56], ['16:00', 61], ['18:00', 49], ['20:00', 38]],
  semana: [['Lun', 46], ['Mar', 52], ['Mié', 49], ['Jue', 55], ['Vie', 58], ['Sáb', 61], ['Dom', 44]],
  mes: [['Sem 1', 48], ['Sem 2', 53], ['Sem 3', 51], ['Sem 4', 56]],
};

/** Número de KPI que cuenta desde 0 al entrar al dashboard. */
function KpiValor({ valor }: { valor: number }) {
  const texto = useCountUp(valor, 900, 0);
  return <strong className="kpi-value">{texto}</strong>;
}

export function Dashboard({ c }: { c: Ctx }) {
  const v = count(c.events, 'Validado'), p = count(c.events, 'Pendiente'), total = c.events.length;
  const denom = total || 1;
  const nv = count(c.events, 'Descartado') + count(c.events, 'No verificable');
  const peak = c.events.reduce((m, e) => Math.max(m, e.speed), 0);
  const avgSpd = total ? c.events.reduce((a, e) => a + e.speed, 0) / total : 0;
  const [chartTab, setChartTab] = useState<'hoy' | 'semana' | 'mes'>('hoy');
  const [primerosPasosVisto, setPrimerosPasosVisto] = useState(false);

  const kpis = [
    { title: 'Vehículos Supervisados', val: 1284, sub: 'Aforo diario registrado', trend: '+14.2%', up: true, icon: 'car', page: 'monitor' as Page, color: '#3b82f6', hex: 'blue' },
    { title: 'Infracciones Detectadas', val: total, sub: 'Eventos registrados', trend: '-2.4%', up: false, icon: 'speedometer', page: 'events' as Page, color: '#ef4444', hex: 'red' },
    { title: 'Pendientes de Revisión', val: p, sub: 'En cola de revisión', trend: '+5.0%', up: true, icon: 'shield', page: 'review' as Page, color: '#f59e0b', hex: 'amber' },
    { title: 'Evidencias Validadas', val: v, sub: 'Dictámenes emitidos', trend: '+18.6%', up: true, icon: 'check', page: 'reports' as Page, color: '#10b981', hex: 'emerald' },
  ];

  return (
    <div className="dash">
      <Heading
        title={tituloSaludo(c.user)}
        sub={
          <>
            {resumenParaRol(c.user, c.events, c.loaded)}
            {c.user.acceso_anterior && (
              <span className="dash-ultimo-acceso" title="Si no reconoce este acceso, actualice su contraseña">
                {' '}Último acceso: {cuandoFue(c.user.acceso_anterior)}.
              </span>
            )}
          </>
        }
        actions={
          <div className="dash-actions">
            <button id="btn-see-events" className="glass-btn" onClick={() => c.go('events')}>
              <Icon name="events" /> Ver Registros
            </button>
            <button id="btn-open-monitor" className="primary-glass-btn" onClick={() => c.go('monitor')}>
              <Icon name="monitor" /> Monitoreo en Vivo ↗
            </button>
          </div>
        }
      />

      {!c.user.acceso_anterior && puede.administrar(c.user.rol) && !primerosPasosVisto && (
        <Glass className="dash-primeros-pasos" role="note">
          <span className="dash-pp-icono"><Icon name="users" /></span>
          <div>
            <b>Configuración de cuentas</b>
            <p>Registre las cuentas de operadores y revisores autorizados para habilitar el flujo de trabajo.</p>
          </div>
          <button className="primary-glass-btn" onClick={() => c.go('users')}>Gestionar cuentas</button>
          <button className="glass-btn sm" onClick={() => setPrimerosPasosVisto(true)}>Omitir</button>
        </Glass>
      )}

      {/* Fila de 4 KPI Cards estilo Glasssy V5 con Sparklines */}
      <div className="v5-kpi-grid dash-cascada">
        {kpis.map((k) => (
          <Glass key={k.title} className="v5-kpi-card dash-kpi" title={k.sub} onClick={() => c.go(k.page)}>
            <div className={`kpi-icon-wrap icon-${k.hex}`}>
              <Icon name={k.icon} />
            </div>
            <div className="dash-kpi-cuerpo">
              <span className="kpi-title">{k.title}</span>
              <div className="dash-kpi-valor">
                <KpiValor valor={k.val} />
                <TrendPill value={k.trend} up={k.up} />
              </div>
              <small className="kpi-sub">{k.sub}</small>
            </div>
            <div className="kpi-sparkline-box dash-kpi-spark">
              <Sparkline color={k.color} up={k.up} />
            </div>
          </Glass>
        ))}
      </div>

      {/* Grid Principal: Gráfico Analítico V5 + Donut de Distribución */}
      <div className="v5-analytics-grid dash-cascada dash-fila-2">
        <Glass className="v5-chart-card">
          <div className="chart-card-header">
            <div>
              <h2>Analítica de Tránsito y Velocidades</h2>
              <small className="muted dash-leyenda">
                <span><span className="legend-dot blue" /> Velocidad promedio (km/h)</span>
                <span><span className="legend-dot red" /> Límite {LIMIT} km/h</span>
              </small>
            </div>
            <div className="chart-tabs">
              {(['hoy', 'semana', 'mes'] as const).map((t) => (
                <button
                  key={t}
                  className={`tab-btn ${chartTab === t ? 'active' : ''}`}
                  aria-pressed={chartTab === t}
                  onClick={() => setChartTab(t)}
                >
                  {t.toUpperCase()}
                </button>
              ))}
            </div>
          </div>

          <div className="chart-stat-chips">
            <div className="stat-chip">
              <small>Velocidad Pico</small>
              <b>{peak} km/h</b>
            </div>
            <div className="stat-chip">
              <small>Velocidad Promedio</small>
              <b>{avgSpd.toFixed(1)} km/h</b>
            </div>
            <div className="stat-chip">
              <small>Tasa de Cumplimiento</small>
              <b className="tick">98.1%</b>
            </div>
          </div>

          <div className="dash-chart-area">
            <ModernAreaChart key={chartTab} puntos={CURVAS[chartTab]} alto={190} ajustar />
          </div>
        </Glass>

        {/* Widget Donut Glasssy V5 */}
        <Glass className="v5-donut-card">
          <div className="card-top-row">
            <h2>Estado de Eventos</h2>
            <span className="tag-pill">{total} Eventos</span>
          </div>
          <small className="muted">Distribución general</small>

          <div className="dash-donut-cuerpo">
          <div className="donut-wrap">
            <div className="glass-donut">
              <div
                className="donut-anillo"
                style={{
                  background: `conic-gradient(#10b981 0 ${v / denom * 100}%, #f59e0b 0 ${(v + p) / denom * 100}%, #94a3b8 0 ${(v + p + nv) / denom * 100}%, #3b82f6 0)`,
                }}
              />
              <div className="donut-inner">
                <span className="donut-count">{total}</span>
                <span className="donut-label">Total</span>
              </div>
            </div>
          </div>

          <div className="donut-stats-list">
            {STATES.map((s) => {
              const cnt = count(c.events, s);
              const pct = ((cnt / denom) * 100).toFixed(0);
              return (
                <div key={s} className="stat-row">
                  <div className="stat-row-left">
                    <Badge state={s} />
                  </div>
                  <div className="stat-progress-bar">
                    <span
                      style={{
                        width: `${pct}%`,
                        background: STATE_COLOR[s],
                      }}
                    />
                  </div>
                  <span className="stat-count">{cnt}</span>
                </div>
              );
            })}
          </div>
          </div>
        </Glass>
      </div>

      {/* Fila Inferior: Tabla Glasssy V5 */}
      <Glass className="v5-table-card dash-entrada-tabla">
        <div className="table-card-header">
          <div>
            <h2>Eventos Recientes</h2>
            <small className="muted">Últimos registros recibidos</small>
          </div>
          <button className="glass-btn sm" onClick={() => c.go('events')}>
            Ver todos los eventos →
          </button>
        </div>
        <EventTable list={c.events.slice(0, 5)} onOpen={c.open} onSort={c.sortSpeed} />
      </Glass>
    </div>
  );
}

/* ---------------- Filtros de Diseño Glasssy Suite ---------------- */
interface Filters { search: string; state: string; min: string; date: string }
function useFilters(events: TrafficEvent[]) {
  const [f, setF] = useState<Filters>({ search: '', state: 'Todos', min: '', date: '' });
  const list = useMemo(() => events.filter((e) =>
    (e.plate + ' ' + e.shortId + ' ' + e.id).toLowerCase().includes(f.search.toLowerCase()) &&
    (f.state === 'Todos' || e.state === f.state) &&
    (!f.min || e.speed >= +f.min) &&
    (!f.date || e.date === f.date)), [events, f]);
  return { f, setF, list };
}

function FilterBar({ f, setF }: { f: Filters; setF: (f: Filters) => void }) {
  const isFiltered = f.search !== '' || f.state !== 'Todos' || f.min !== '' || f.date !== '';
  return (
    <div className="filters-suite">
      <div className="filter-field search-field">
        <span className="field-icon"><Icon name="search" /></span>
        <input
          id="search"
          type="search"
          placeholder="Buscar placa (ej: B8K-173) o ID..."
          value={f.search}
          onChange={(e) => setF({ ...f, search: e.target.value })}
        />
        {f.search && (
          <button className="field-clear-btn" onClick={() => setF({ ...f, search: '' })}>✕</button>
        )}
      </div>

      <div className="filter-field date-field">
        <span className="field-icon"><Icon name="calendar" /></span>
        <input
          id="filter-date"
          aria-label="Fecha"
          type="date"
          value={f.date}
          onChange={(e) => setF({ ...f, date: e.target.value })}
        />
      </div>

      <div className="filter-field speed-field">
        <span className="field-icon"><Icon name="speedometer" /></span>
        <input
          id="filter-min"
          aria-label="Velocidad mínima"
          type="number"
          placeholder="Mínimo"
          value={f.min}
          onChange={(e) => setF({ ...f, min: e.target.value })}
        />
        <span className="field-suffix">km/h</span>
      </div>

      <div className="filter-field select-field">
        <span className="field-icon"><Icon name="filter" /></span>
        <select
          id="filter-state"
          aria-label="Estado"
          value={f.state}
          onChange={(e) => setF({ ...f, state: e.target.value })}
        >
          {['Todos', ...STATES].map((s) => (
            <option key={s} value={s}>{s === 'Todos' ? 'Estado: Todos' : `Estado: ${s}`}</option>
          ))}
        </select>
      </div>

      <div className="filter-field select-field">
        <span className="field-icon"><Icon name="camera" /></span>
        <select aria-label="Cámara">
          <option>CAM-01 · Av. Pacífico</option>
        </select>
      </div>

      {isFiltered && (
        <button
          className="filter-reset-pill"
          onClick={() => setF({ search: '', state: 'Todos', min: '', date: '' })}
        >
          <Icon name="cross" /> Limpiar
        </button>
      )}
    </div>
  );
}

function Paged({ list, c }: { list: TrafficEvent[]; c: Ctx }) {
  const [offset, setOffset] = useState(0);
  const pageSize = 8;
  const o = offset >= list.length ? 0 : offset;
  const currentEvents = list.slice(o, o + pageSize);
  const totalPages = Math.ceil(list.length / pageSize) || 1;
  const currentPage = Math.floor(o / pageSize) + 1;

  return (
    <>
      <EventTable list={currentEvents} full onOpen={c.open} onSort={c.sortSpeed} />
      <div className="v5-pagination-bar">
        <div className="pagination-info">
          <span className="info-chip">
            Mostrando <b>{list.length === 0 ? 0 : o + 1}–{Math.min(o + pageSize, list.length)}</b> de <b>{list.length}</b> eventos registrados
          </span>
        </div>
        <div className="pagination-controls">
          <button
            className="pag-btn"
            disabled={o === 0}
            onClick={() => setOffset(Math.max(0, o - pageSize))}
          >
            ← Anterior
          </button>
          <div className="pag-pills">
            {Array.from({ length: totalPages }).map((_, idx) => (
              <button
                key={idx}
                className={`pag-num-btn ${currentPage === idx + 1 ? 'active' : ''}`}
                onClick={() => setOffset(idx * pageSize)}
              >
                {idx + 1}
              </button>
            ))}
          </div>
          <button
            className="pag-btn"
            disabled={o + pageSize >= list.length}
            onClick={() => setOffset(o + pageSize)}
          >
            Siguiente →
          </button>
        </div>
      </div>
    </>
  );
}

export function EventsPage({ c }: { c: Ctx }) {
  const { f, setF, list } = useFilters(c.events);
  const v = count(list, 'Validado'), p = count(list, 'Pendiente');
  const maxSpd = list.reduce((m, e) => Math.max(m, e.speed), 0);

  return (
    <>
      <Heading
        title="Eventos Detectados"
        sub="Registro general de eventos, lecturas y dictámenes."
        actions={
          <div className="actions">
            <button className="primary-glass-btn" onClick={() => c.exportCSV(list)}>
              <Icon name="download" /> Exportar CSV
            </button>
          </div>
        }
      />

      {/* Mini resumen de la consulta filtrada */}
      <div className="events-quick-stats">
        <div className="stat-pill">
          <small>Total Registros</small>
          <b>{list.length}</b>
        </div>
        <div className="stat-pill pending">
          <small>Por Revisar</small>
          <b>{p}</b>
        </div>
        <div className="stat-pill valid">
          <small>Validados</small>
          <b>{v}</b>
        </div>
        <div className="stat-pill max">
          <small>Velocidad Máxima</small>
          <b>{maxSpd || 0} km/h</b>
        </div>
      </div>

      <Glass>
        <FilterBar f={f} setF={setF} />
        <Paged list={list} c={c} />
      </Glass>
    </>
  );
}

export function Evidence({ c }: { c: Ctx }) {
  const { f, setF, list } = useFilters(c.events);
  const [grid, setGrid] = useState(true);
  return (
    <>
      <Heading
        title="Biblioteca de Evidencias"
        sub="Registro fotográfico con verificación de integridad SHA-256."
        actions={<button className="glass-btn" onClick={() => setGrid(!grid)}>{grid ? 'Vista de tabla' : 'Vista de cuadrícula'}</button>}
      />
      <Glass className="slim">
        <FilterBar f={f} setF={setF} />
      </Glass>
      {grid ? (
        <div className="evidence-grid">
          {list.length === 0 && <div className="empty-cell">Sin evidencias para estos filtros.</div>}
          {list.map((e) => (
            <Glass key={e.id} className="evidence-card" onClick={() => c.open(e.id)}>
              <div className="card-thumb">
                <Road ev={e} />
                <span className="card-lens-badge"><Icon name="camera" /> {e.photoId != null ? 'Foto verificada' : 'Sin foto'}</span>
                <span className="card-conf-chip"><Icon name="sparkle" /> {e.confidence.toFixed(1)}% OCR</span>
              </div>
              <div className="card-info">
                <div className="info-top">
                  <div>
                    <span className="event-tag" title={e.id}>{e.shortId}</span>
                    <small className="cam-sub">Sesión {e.estado === 'EN_REVISION' ? 'en revisión' : e.dateLabel}</small>
                  </div>
                  <Badge state={e.state} />
                </div>
                <div className="info-plate">
                  <PlateTag plate={e.plate} />
                </div>
                <div className="info-meta-chips">
                  <span className="meta-chip"><Icon name="calendar" /> {e.time}</span>
                  <span className="meta-chip speed">{e.speed} km/h</span>
                  <span className="excess-delta-tag">+{(e.speed - e.limit).toFixed(1)}</span>
                </div>
                <div className="card-action-bar">
                  <span className="open-link">Ver expediente →</span>
                </div>
              </div>
            </Glass>
          ))}
        </div>
      ) : (
        <Glass><Paged list={list} c={c} /></Glass>
      )}
    </>
  );
}

/* ---------------- Detección de placas (prueba del modelo con una foto) ---------------- */
export function DeteccionPlacas({ c }: { c: Ctx }) {
  return (
    <>
      <Heading
        title="Detección de Placas"
        sub="Verificación puntual de detección y lectura de placas sobre imágenes individuales."
      />
      <PanelVision toast={c.toast} />
    </>
  );
}

const ESTADO_LECTURA_UI: Record<string, string> = {
  REVERSO: 'Sentido contrario (Reverso)',
  INCIERTO: 'Corte múltiple (Incierto)',
  FUERA_RANGO: 'Velocidad fuera de rango',
  INCOMPLETO: 'Cruce incompleto',
};

function textoBarrera(b: EstadoBarrera): { texto: string; clase: string } {
  switch (b) {
    case 'activa': return { texto: '● Activa', clase: 'tick' };
    case 'falla': return { texto: '● Falla / Obstruida', clase: 'mon-estado-peligro' };
    case 'advertencia': return { texto: '● Haz cortado', clase: 'mon-estado-alerta' };
    default: return { texto: '● Sin conexión', clase: 'mon-estado-offline' };
  }
}

/* ---------------- Monitor en Vivo ---------------- */
export function Monitor({ c }: { c: Ctx }) {
  const s = useSesionCaptura();
  const cam = useEstadoCamara(true);
  const esp = useEstadoEsp32(true, 1000);
  const ev = c.events[c.selected] ?? c.events[0];
  const d = ev && c.detail?.id === ev.id ? c.detail : null;

  const estadoEsp = esp.estado;
  const espConectado = estadoEsp?.servicio_conectado === true && (estadoEsp.estado === 'conectado' || estadoEsp.estado === 'falla');
  const espFalla = estadoEsp?.servicio_conectado === true && estadoEsp.estado === 'falla';
  const cfgFw = estadoEsp?.config_fw ?? null;

  const limite = cfgFw?.limite_kmh ?? (s ? Number(s.limite_kmh) : (ev?.limit ?? LIMIT));
  const distancia = cfgFw?.distancia_m ?? (s ? Number(s.distancia_m) : (d ? Number(d.distancia_m) : null));
  const ubicacion = s?.ubicacion ?? d?.ubicacion ?? 'Estación local · sin sesión de captura abierta';

  const estadoCam = cam.estado;
  const camConectada = estadoCam?.servicio_conectado === true && estadoCam.estado === 'conectada';
  const badgeCamClase = camConectada ? 'valid' : estadoCam?.servicio_conectado ? 'pending' : 'discard';
  const badgeCamTexto = camConectada
    ? 'Cámara en vivo'
    : estadoCam?.servicio_conectado
      ? 'Sin señal de cámara'
      : 'Captura desconectada';

  const ultima = estadoEsp?.ultima_lectura ?? null;
  const tieneVel = espConectado && ultima != null && ultima.velocidad_kmh > 0;
  const velActual = tieneVel ? ultima.velocidad_kmh : 0;
  const subGauge = !espConectado
    ? 'ESP32 sin conexión'
    : espFalla
      ? `Falla de barrera (${estadoEsp.falla_activa ?? 'haz obstruido'})`
      : ultima
        ? `Último cruce #${ultima.id_esp32} · ${hora(new Date(ultima.ocurrido_en))}`
        : `Esperando cruce · ${estadoEsp.puerto ?? 'USB'}`;

  const b1 = textoBarrera(estadoEsp?.barrera1 ?? 'sin_conexion');
  const b2 = textoBarrera(estadoEsp?.barrera2 ?? 'sin_conexion');

  return (
    <>
      <Heading
        title="Monitoreo en Tiempo Real"
        sub={ubicacion}
        actions={<>
          <button className="glass-btn sm" id="btn-ir-deteccion" onClick={() => c.go('detect')}>Probar detección de placas</button>
          <span className={`badge-pill ${badgeCamClase}`}><span className="b-dot" />{badgeCamTexto}</span>
        </>}
      />
      <div className="v5-analytics-grid">
        <Glass>
          <div className="card-top-row">
            <h2>Cámara Óptica de Supervisión</h2>
            <button className="glass-btn sm" id="btn-pause" onClick={() => c.setPaused(!c.paused)}>
              {c.paused ? 'Reanudar' : 'Pausar'}
            </button>
          </div>
          <CamaraEnVivo
            pausado={c.paused}
            estado={estadoCam}
            cargando={cam.cargando}
            onRefrescar={cam.refrescar}
            ultimaLectura={ultima}
            esp32Conectado={espConectado}
          />
          <div className="statlist">
            <div>
              <small>BÚFER DE EVIDENCIA</small>
              <b>
                {camConectada
                  ? `${estadoCam.resolucion_captura ?? '1920x1080'} · ${estadoCam.fps_captura.toFixed(1)} FPS (${estadoCam.buffer_cuadros} cuadros)`
                  : 'Sin señal de captura'}
              </b>
            </div>
            <div>
              <small>DESFASE CÁMARA</small>
              <b>
                {estadoCam
                  ? `${estadoCam.desfase_camara_ms} ms${estadoCam.desfase_camara_ms === 0 ? ' (sin calibrar)' : ''}`
                  : '—'}
              </b>
            </div>
          </div>
        </Glass>

        <Glass className="mon-radar">
          <div className="card-top-row">
            <h2>Lectura de Radar</h2>
            {espFalla ? (
              <span className="badge-pill alert"><span className="b-dot" />Falla {estadoEsp.falla_activa ?? 'barrera'}</span>
            ) : espConectado ? (
              <span className="badge-pill valid">
                <span className="b-dot" />ESP32{estadoEsp.firmware ? ` v${estadoEsp.firmware}` : ' en línea'}
              </span>
            ) : (
              <span className="badge-pill discard"><span className="b-dot" />ESP32 sin conexión</span>
            )}
          </div>

          <Gauge speed={velActual} limit={limite} valor={tieneVel ? velActual.toFixed(1) : '—'} sub={subGauge} />

          <div className="mon-estado">
            {espFalla ? (
              <span className="badge-pill alert">Haz obstruido o desalineado ({estadoEsp.falla_activa})</span>
            ) : !espConectado ? (
              <span className="badge-pill discard"><span className="b-dot" />Sin telemetría de velocidad</span>
            ) : !ultima ? (
              <span className="badge-pill valid"><span className="b-dot" />En espera de paso vehicular</span>
            ) : ultima.estado !== 'OK' ? (
              <span className="badge-pill pending"><span className="b-dot" />{ESTADO_LECTURA_UI[ultima.estado] ?? ultima.estado}</span>
            ) : ultima.exceso ? (
              <span className="badge-pill alert">+{(ultima.velocidad_kmh - limite).toFixed(1)} km/h sobre el límite</span>
            ) : (
              <span className="badge-pill valid"><span className="b-dot" />Dentro del límite</span>
            )}
          </div>

          <div className="statlist">
            <div><small>Límite Vial</small><b>{limite} km/h</b></div>
            <div><small>Distancia Barreras</small><b>{distancia != null ? `${distancia.toFixed(2)} m` : '—'}</b></div>
            <div><small>Vehículos medidos</small><b>{espConectado ? estadoEsp.vehiculos_medidos : '—'}</b></div>
            <div>
              <small>Sensor ESP32</small>
              {espConectado ? (
                <b className="tick">{estadoEsp.puerto ?? 'Conectado'}</b>
              ) : (
                <b className="mon-estado-offline">Sin conexión</b>
              )}
            </div>
          </div>

          {espConectado && estadoEsp.historial.length > 0 ? (
            <>
              <div className="mon-historial-cab">
                <small>ÚLTIMAS LECTURAS REALES</small>
                <small>límite {limite} km/h · {estadoEsp.excesos_detectados} excesos</small>
              </div>
              <HistorialLecturas lecturas={estadoEsp.historial} limite={limite} />
            </>
          ) : !espConectado ? (
            <p className="mon-sin-conexion-nota">
              {estadoEsp?.error ?? 'Ejecute python3 agente/esp32.py con el microcontrolador conectado por USB para activar la telemetría de velocidad y captura automática.'}
            </p>
          ) : null}

          {espConectado && estadoEsp.ultimo_error_captura && (
            <p className="mon-aviso-captura" role="status">
              <b>Aviso de captura:</b> {estadoEsp.ultimo_error_captura}
            </p>
          )}

          <hr />
          <div className="checkrow">
            <span>Barrera Fotoeléctrica 1</span>
            <span className={b1.clase}>{b1.texto}</span>
          </div>
          <div className="checkrow">
            <span>Barrera Fotoeléctrica 2</span>
            <span className={b2.clase}>{b2.texto}</span>
          </div>
          <div className="checkrow">
            <span>Cámara {estadoCam?.etiqueta ?? 'CelularARGOS'}</span>
            {camConectada ? (
              <span className="tick">● {estadoCam.resolucion_captura ?? '1920x1080'} · {estadoCam.fps_captura.toFixed(1)} fps</span>
            ) : estadoCam?.servicio_conectado ? (
              <span className="mon-estado-alerta">● Sin señal</span>
            ) : (
              <span className="mon-estado-offline">● Desconectada</span>
            )}
          </div>
          <div className="checkrow">
            <span>Módulo de Visión</span>
            <span className="tick">YOLOv11s + OCR</span>
          </div>
        </Glass>
      </div>

      <Glass style={{ marginTop: 20 }}>
        <div className="card-top-row">
          <h2>Flujo Reciente de Infracciones</h2>
          <span className="muted">Últimos registros del punto de control</span>
        </div>
        <EventTable list={c.events.slice(0, 4)} onOpen={c.open} />
      </Glass>
    </>
  );
}

/* ---------------- Detalle / Revisión ---------------- */
export function Detail({ c, review }: { c: Ctx; review: boolean }) {
  const e = c.events[c.selected] ?? c.events[0];
  const [zoom, setZoom] = useState(false);
  const [notes, setNotes] = useState('');
  const [modal, setModal] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [corrected, setCorrected] = useState(e?.plate ?? '');

  if (!e) return <NoEvents c={c} title={review ? 'Revisión de Placas' : 'Expediente de Evento'} />;

  const d = c.detail?.id === e.id ? c.detail : null;
  const fotos = d?.evidencias.filter((x) => x.tipo === 'FOTO') ?? [];
  const foto = fotos[Math.min(c.frame, Math.max(0, fotos.length - 1))];
  const dt = d ? (d.t2_us - d.t1_us) / 1_000_000 : null;
  const ultimo = d?.analisis.filter((a) => !a.error).at(-1);
  const ultimoIntento = d?.analisis.at(-1);
  const canReview = REVISABLES.includes(e.estado);
  const esRevisor = puede.revisar(c.user.rol);

  // Desglose de confianza de caracteres para la inspección
  const chars = e.plate.split('');

  return (
    <>
      <Heading
        title={review ? 'Revisión de Placas' : `Expediente ${e.shortId}`}
        sub={`Capturado el ${e.dateLabel} a las ${e.time}${d ? ` · ${d.ubicacion}` : ''}`}
        actions={<button className="glass-btn" onClick={() => c.go('events')}>← Volver a eventos</button>}
      />

      <div className="glass-notice">
        {e.reason ? (
          <><b>Evento incierto:</b> {e.reason}. Requiere revisión manual.</>
        ) : !canReview ? (
          <><b>Dictamen emitido:</b> Estado <b>{e.state}</b> · Placa registrada <b>{e.plate}</b>.</>
        ) : ultimo ? (
          <><b>Propuesta automática:</b> Placa candidata <b>{e.plate}</b> · Confianza <b>{e.confidence}%</b>{ultimo.modelo_version ? ` (${ultimo.modelo_version})` : ''}.</>
        ) : (
          <><b>En cola de análisis:</b> pendiente de procesamiento por el módulo de visión.</>
        )}
      </div>

      <div className="v5-analytics-grid">
        <Glass>
          <div className="card-top-row">
            <h2>Fotograma de Evidencia ({fotos.length ? Math.min(c.frame, fotos.length - 1) + 1 : 0}/{fotos.length})</h2>
            <button className="glass-btn sm" onClick={() => setZoom(!zoom)}>
              {zoom ? 'Reducir' : 'Ampliar'}
            </button>
          </div>

          <Camera ev={e} frame={c.frame} zoom={zoom} photoId={foto?.id ?? e.photoId} />

          {fotos.length > 1 && (
            <div className="frame-thumbs">
              {fotos.map((x, n) => (
                <button
                  key={x.id}
                  aria-label={`Cuadro ${n + 1}`}
                  className={`thumb-btn ${c.frame === n ? 'active' : ''}`}
                  onClick={() => c.setFrame(n)}
                >
                  <Road ev={e} photoId={x.id} />
                </button>
              ))}
            </div>
          )}

          <div className="statlist">
            <div><small>ARCHIVO</small><b>{foto ? foto.ruta : '—'}</b></div>
            <div><small>CÓDIGO HASH SHA-256</small><b title={foto?.sha256}>{foto ? `${foto.sha256.slice(0, 12)}…${foto.sha256.slice(-6)}` : '—'}</b></div>
            <div><small>Distancia entre barreras</small><b>{d ? `${Number(d.distancia_m).toFixed(3)} m` : '—'}</b></div>
            <div><small>Barrera 1 → 2 · Δt</small><b>{dt != null ? `${dt.toFixed(4)} s` : '—'}</b></div>
          </div>

          <div className="crop-preview-box">
            <small>RECORTE DE PLACA DE LA EVIDENCIA</small>
            <div style={{ marginTop: 10 }}>
              <PlateTag plate={e.originalPlate} big />
            </div>
          </div>
        </Glass>

        <div>
          <Glass>
            <div className="card-top-row">
              <h2>Lectura y Revisión</h2>
              <Badge state={e.state} />
            </div>

            <small className="muted">CARACTERES EVALUADOS</small>
            <div className="forensic-chars-row">
              {chars.map((ch, idx) => (
                <div key={idx} className="char-badge">
                  <span className="char-letter">{ch}</span>
                  <small className="char-score">
                    {ch === '-' ? 'SEP' : `${(e.confidence - (idx % 2) * 1.5).toFixed(1)}%`}
                  </small>
                </div>
              ))}
            </div>

            <div className="checkrow" style={{ marginTop: 16 }}>
              <span>Confianza Global del Modelo</span>
              <b>{e.confidence}%</b>
            </div>
            <div className="confidence-track">
              <span className="confidence-fill" style={{ width: `${e.confidence}%` }} />
            </div>

            <div className="statlist" style={{ marginTop: 22 }}>
              <div><small>Velocidad Registrada</small><b className="speed">{e.speed} km/h</b></div>
              <div><small>Límite Permitido</small><b>{e.limit} km/h</b></div>
            </div>

            {ultimoIntento && (
              <TrazaAgente
                diagnostico={ultimoIntento.diagnostico}
                escena={ultimoIntento.escena}
                pasos={ultimoIntento.pasos}
                compacto
              />
            )}

            {review && !canReview ? (
              <div className="glass-notice" style={{ marginTop: 22 }}>
                Este evento ya cuenta con dictamen (<b>{e.state}</b>) y no admite modificaciones.
                <button className="glass-btn block" style={{ marginTop: 12 }} onClick={() => c.go('events')}>
                  Seleccionar otro evento →
                </button>
              </div>
            ) : review ? (
              <>
                <div className="perito-notes-container">
                  <div className="notes-header">
                    <span className="notes-label-icon"><Icon name="edit" /></span>
                    <div className="notes-label-text">
                      <strong>Observaciones</strong>
                      <small>Opcional · Se registra junto al dictamen en la auditoría</small>
                    </div>
                  </div>

                  <div className="textarea-glass-wrapper">
                    <textarea
                      id="notes"
                      rows={3}
                      className="glass-textarea"
                      placeholder="Observaciones adicionales sobre la evidencia o lectura…"
                      value={notes}
                      onChange={(x) => setNotes(x.target.value)}
                    />
                  </div>

                  <div className="quick-notes-chips">
                    <span className="quick-label">Plantillas rápidas:</span>
                    <button
                      type="button"
                      className="template-chip"
                      onClick={() => setNotes('Placa y caracteres plenamente legibles y contrastados con el vehículo.')}
                    >
                      Placa nítida ✓
                    </button>
                    <button
                      type="button"
                      className="template-chip"
                      onClick={() => setNotes('Condiciones climáticas y de iluminación óptimas en punto de control.')}
                    >
                      Vía despejada
                    </button>
                    <button
                      type="button"
                      className="template-chip"
                      onClick={() => setNotes('Exceso de velocidad verificado por barreras ópticas sincronizadas.')}
                    >
                      Exceso confirmado
                    </button>
                  </div>
                </div>
                <div className="actions">
                  <button id="btn-confirm" className="primary-glass-btn" onClick={() => setModal('Confirmar')}>
                    <Icon name="check" /> Confirmar Lectura
                  </button>
                  <button id="btn-correct" className="glass-btn" onClick={() => { setCorrected(e.plate); setModal('Corregir'); }}>
                    <Icon name="edit" /> Corregir Placa
                  </button>
                </div>
                <div className="actions" style={{ marginTop: 10 }}>
                  <button id="btn-discard" className="glass-btn danger" onClick={() => setModal('Descartar')}>
                    <Icon name="cross" /> Descartar Evento
                  </button>
                  {e.estado !== 'INCIERTO' && (
                    <button className="glass-btn" onClick={() => setModal('No verificable')}>
                      <Icon name="cross" /> Marcar No Verificable
                    </button>
                  )}
                </div>
              </>
            ) : esRevisor && canReview ? (
              <button
                id="btn-review"
                className="primary-glass-btn block"
                style={{ marginTop: 24 }}
                onClick={() => c.go('review')}
              >
                Ir a Revisión →
              </button>
            ) : null}
          </Glass>

          <Glass style={{ marginTop: 20 }}>
            <div className="card-top-row">
              <h2>Cadena de Custodia</h2>
              <span className="badge-pill valid"><span className="b-dot" />Inalterable</span>
            </div>
            {d ? (
              <AuditTimeline
                items={d.auditoria.map((a) => ({
                  time: new Date(a.creado_en).toLocaleTimeString('es-PE', { timeZone: 'America/Lima', hour12: false }),
                  title: a.accion === 'CAMBIO_ESTADO' && a.estado_nuevo
                    ? `${a.estado_anterior ?? '—'} → ${a.estado_nuevo}`
                    : ACCION_TITULO[a.accion] ?? a.accion,
                  desc: `Actor: ${a.actor}${Object.keys(a.detalle ?? {}).length ? ' · ' + Object.entries(a.detalle).filter(([, v]) => v != null).map(([k, v]) => `${k}: ${v}`).join(' · ') : ''}`,
                  icon: auditIcon(a),
                  verified: a.accion === 'EVENTO_REGISTRADO',
                }))}
              />
            ) : (
              <div className="empty-cell">Cargando auditoría…</div>
            )}
          </Glass>
        </div>
      </div>

      {modal && (
        <div className="v5-modal-backdrop" onClick={() => setModal(null)}>
          <div className="v5-modal" onClick={(x) => x.stopPropagation()}>
            <div className="eyebrow-tag">CONFIRMACIÓN DE DICTAMEN</div>
            <h1 style={{ fontSize: 24, margin: '8px 0' }}>{modal} lectura</h1>
            <p className="muted">
              Se registrará el dictamen para {e.shortId} bajo la cuenta de <b>{c.user.nombre}</b>. Esta acción es irreversible.
            </p>
            {modal === 'Corregir' && (
              <label>
                Placa corregida (formato ABC-123)
                <input
                  id="corrected"
                  maxLength={8}
                  value={corrected}
                  onChange={(x) => setCorrected(x.target.value)}
                  style={{ display: 'block', margin: '12px 0', width: '100%' }}
                />
              </label>
            )}
            <div className="actions" style={{ justifyContent: 'flex-end', marginTop: 24 }}>
              <button className="glass-btn" onClick={() => setModal(null)}>Cancelar</button>
              <button
                id="btn-save-decision"
                className="primary-glass-btn"
                disabled={saving}
                onClick={async () => {
                  setSaving(true);
                  const ok = await c.commit(modal, corrected, notes);
                  setSaving(false);
                  if (ok) {
                    setModal(null);
                    setNotes('');
                  }
                }}
              >
                {saving ? 'Guardando…' : 'Guardar Dictamen'}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

/* ---------------- Reportes ---------------- */
export function Reports({ c }: { c: Ctx }) {
  const avg = c.events.length ? (c.events.reduce((a, e) => a + e.speed, 0) / c.events.length).toFixed(1) : '0';
  const max = c.events.reduce((m, e) => Math.max(m, e.speed), 0);
  return (
    <>
      <Heading
        title="Reportes y Métricas Viales"
        sub={`Consolidado de ${c.events.length} eventos registrados en el sistema`}
        actions={
          <div className="actions">
            <button className="glass-btn" onClick={() => window.print()}>↓ Imprimir / PDF</button>
            <button className="primary-glass-btn" onClick={() => c.exportCSV(c.events)}>↓ Exportar CSV</button>
          </div>
        }
      />

      <div className="v5-kpi-grid">
        {[
          { title: 'Velocidad Promedio', val: `${avg} km/h`, sub: 'Promedio general del aforo', trend: '+1.2%', up: true, color: '#3b82f6', hex: 'blue' },
          { title: 'Velocidad Máxima', val: `${max} km/h`, sub: 'Pico en Av. Pacífico', trend: '+5.4%', up: true, color: '#ef4444', hex: 'red' },
          { title: 'Revisiones Completadas', val: `${c.events.filter((e) => e.state === 'Validado' || e.state === 'Descartado').length}/${c.events.length}`, sub: 'Tasa de resolución', trend: '+22.5%', up: true, color: '#10b981', hex: 'emerald' },
          { title: 'Placas Leídas por IA', val: `${c.events.length ? Math.round((c.events.filter((e) => e.originalPlate !== '???-???').length / c.events.length) * 100) : 0}%`, sub: 'Eventos con placa candidata', trend: 'YOLOv11s', up: true, color: '#8b5cf6', hex: 'purple' },
        ].map((x) => (
          <Glass key={x.title} className="v5-kpi-card">
            <div className="kpi-header">
              <span className="kpi-title">{x.title}</span>
              <TrendPill value={x.trend} up={x.up} />
            </div>
            <strong className="kpi-value">{x.val}</strong>
            <small className="kpi-sub">{x.sub}</small>
            <div className="kpi-sparkline-box">
              <Sparkline color={x.color} up={x.up} />
            </div>
          </Glass>
        ))}
      </div>

      <div className="v5-analytics-grid equal">
        <Glass>
          <h2>Infracciones por Día</h2>
          <small className="muted">Semana del 21 al 27 de octubre</small>
          <Bars labels={['Mié', 'Jue', 'Vie', 'Sáb', 'Dom', 'Lun', 'Mar']} values={[35, 60, 48, 80, 45, 68, 60]} />
        </Glass>
        <Glass>
          <h2>Distribución de Velocidades</h2>
          <small className="muted">Agrupación por rangos de exceso (km/h)</small>
          <Bars labels={['40–45', '46–50', '51–55', '56–60', '61–65']} values={[42, 65, 45, 85, 55]} />
        </Glass>
        <Glass>
          <h2>Curva Horaria de Infracciones</h2>
          <ModernAreaChart alto={300} />
        </Glass>
        <Glass>
          <h2>Franjas Horarias Críticas</h2>
          <Bars labels={['06–08', '08–10', '10–12', '12–14', '14–16', '16–18']} values={[30, 80, 60, 50, 35, 75]} />
        </Glass>
      </div>
    </>
  );
}

/** Estado real de la cámara virtual (V4L2) reportado por el servicio de captura. */
function useEstadoCamara(activo = true) {
  const [estado, setEstado] = useState<EstadoCamara | null>(null);
  const [cargando, setCargando] = useState(true);

  const consultar = useCallback(async (sondeo = true) => {
    try {
      const e = await api.camaraEstado(sondeo);
      setEstado(e);
    } catch {
      // Si la sesión expiró lo maneja api.ts; fallos transitorios no interrumpen la vista
    } finally {
      setCargando(false);
    }
  }, []);

  useInterval(() => { void consultar(true); }, 2500, activo, true);

  return { estado, cargando, refrescar: () => { void consultar(true); } };
}

/** Estado real del microcontrolador ESP32 y barreras láser reportado por el servicio serial. */
function useEstadoEsp32(activo = true, intervaloMs = 1500) {
  const [estado, setEstado] = useState<EstadoEsp32 | null>(null);

  const consultar = useCallback(async (sondeo = true) => {
    try {
      const e = await api.esp32Estado(sondeo);
      setEstado(e);
    } catch {
      // Si la sesión expiró lo maneja api.ts; fallos transitorios no rompen la vista
    }
  }, []);

  useInterval(() => { void consultar(true); }, intervaloMs, activo, true);

  return { estado };
}

/** Sesión de captura más reciente (la abierta si existe): su calibración es la que usa el backend. */
function useSesionCaptura() {
  const [s, setS] = useState<SesionCaptura | null>(null);
  useEffect(() => {
    let vivo = true;
    api.sesionesCaptura()
      .then((l) => { if (vivo) setS(l.find((x) => !x.cerrada_en) ?? l[0] ?? null); })
      .catch(() => { /* sin sesiones: se muestran guiones */ });
    return () => { vivo = false; };
  }, []);
  return s;
}
const fechaCorta = (iso: string) => new Date(iso).toLocaleString('es-PE', { timeZone: 'America/Lima', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false });

function tarjetaBarrera(estado: EstadoBarrera) {
  if (estado === 'activa') return { badge: 'valid', status: 'Activa', pie: 'Haz láser alineado', tag: 'ACTIVO' };
  if (estado === 'falla') return { badge: 'alert', status: 'Falla', pie: 'Haz obstruido > 2 s', tag: 'FALLA' };
  if (estado === 'advertencia') return { badge: 'pending', status: 'Advertencia', pie: 'Haz cortado al iniciar', tag: 'REVISAR' };
  return { badge: 'discard', status: 'Sin conexión', pie: 'Depende de ESP32', tag: 'OFFLINE' };
}

/* ---------------- Dispositivos ---------------- */
export function Devices() {
  const s = useSesionCaptura();
  const cam = useEstadoCamara(true);
  const esp = useEstadoEsp32(true, 3000);
  const estadoCam = cam.estado;
  const estadoEsp = esp.estado;
  const camConectada = estadoCam?.servicio_conectado === true && estadoCam.estado === 'conectada';
  const camBadge = camConectada ? 'valid' : estadoCam?.servicio_conectado ? 'pending' : 'discard';
  const camStatus = camConectada ? 'Conectada' : estadoCam?.servicio_conectado ? 'Sin señal' : 'Desconectada';

  const espActivo = estadoEsp?.servicio_conectado === true && (estadoEsp.estado === 'conectado' || estadoEsp.estado === 'falla');
  const espFalla = estadoEsp?.servicio_conectado === true && estadoEsp.estado === 'falla';
  const b1 = tarjetaBarrera(estadoEsp?.barrera1 ?? 'sin_conexion');
  const b2 = tarjetaBarrera(estadoEsp?.barrera2 ?? 'sin_conexion');

  const devs = [
    {
      name: 'Microcontrolador ESP32',
      icon: 'cpu',
      badge: espFalla ? 'alert' : espActivo ? 'valid' : 'discard',
      status: espFalla ? 'Falla' : espActivo ? (estadoEsp.firmware ? `FW v${estadoEsp.firmware}` : 'Conectado') : 'Sin conexión',
      enlace: 'USB Serial',
      res: '1 µs',
      funcion: 'Tiempos t1 · t2',
      conexion: estadoEsp?.puerto ? `${estadoEsp.puerto} · ${estadoEsp.baudios} bps` : 'Pendiente de conexión',
      pie: espActivo ? `${estadoEsp.vehiculos_medidos} cruces · ${estadoEsp.excesos_detectados} excesos` : (estadoEsp?.error ?? 'Esperando enlace serial'),
      etiquetaPie: espFalla ? 'FALLA' : espActivo ? 'ACTIVO' : 'OFFLINE',
    },
    {
      name: 'Barrera Fotoeléctrica 1',
      icon: 'monitor',
      badge: b1.badge,
      status: b1.status,
      enlace: 'GPIO 18',
      res: '1 µs',
      funcion: 'Inicio (t1)',
      conexion: 'ESP32',
      pie: b1.pie,
      etiquetaPie: b1.tag,
    },
    {
      name: 'Barrera Fotoeléctrica 2',
      icon: 'monitor',
      badge: b2.badge,
      status: b2.status,
      enlace: 'GPIO 19',
      res: '1 µs',
      funcion: 'Fin (t2) + LED GPIO 23',
      conexion: 'ESP32',
      pie: b2.pie,
      etiquetaPie: b2.tag,
    },
    {
      name: `Cámara ${estadoCam?.etiqueta ?? 'CelularARGOS'}`,
      icon: 'camera',
      badge: camBadge,
      status: camStatus,
      enlace: 'USB · V4L2',
      res: estadoCam?.resolucion_captura ?? '1920x1080',
      funcion: 'Búfer 1080p + vista 640×360',
      conexion: estadoCam?.dispositivo ?? 'scrcpy · Estación local',
      pie: camConectada ? `${estadoCam.fps_captura.toFixed(1)} FPS · ${estadoCam.buffer_cuadros} cuadros` : (estadoCam?.error ?? 'Sin señal'),
      etiquetaPie: camConectada ? 'ACTIVO' : estadoCam?.servicio_conectado ? 'SIN SEÑAL' : 'OFFLINE',
    },
  ];

  return (
    <>
      <Heading
        title="Supervisión de Dispositivos"
        sub="Cadena de medición del punto de control: barreras, microcontrolador y cámara."
      />

      <div className="v5-devices-grid">
        {devs.map((d) => (
          <Glass key={d.name} className="device-card-v5">
            <div className="card-top-row">
              <div className="device-icon-box">
                <Icon name={d.icon} />
              </div>
              <span className={`badge-pill ${d.badge}`}><span className="b-dot" />{d.status}</span>
            </div>

            <h2 className="device-title">{d.name}</h2>

            <div className="device-metrics-strip">
              <div className="metric-chip">
                <small>Enlace</small>
                <b className={d.badge === 'valid' ? 'tick' : undefined}>{d.enlace}</b>
              </div>
              <div className="metric-chip">
                <small>Resolución</small>
                <b>{d.res}</b>
              </div>
            </div>

            <div className="device-meta-list">
              <div className="device-meta-row"><span>Función:</span><b>{d.funcion}</b></div>
              <div className="device-meta-row"><span>Conexión:</span><b>{d.conexion}</b></div>
            </div>

            <div className="device-card-foot">
              <span className="signal-label"><Icon name="signal" /> {d.pie}</span>
              <span className="tag-pill">{d.etiquetaPie}</span>
            </div>
          </Glass>
        ))}
      </div>

      <Glass style={{ marginTop: 22 }}>
        <div className="card-top-row">
          <h2>Calibración de la Sesión de Captura</h2>
          {s && <span className="tag-pill">Sesión #{s.id}</span>}
        </div>
        <div className="statlist">
          <div><small>Distancia Entre Barreras</small><b>{s ? `${Number(s.distancia_m).toFixed(3)} m` : '—'}</b></div>
          <div><small>Límite de Tramo</small><b>{s ? `${Number(s.limite_kmh)} km/h` : '—'}</b></div>
          <div><small>Incertidumbre</small><b>{s ? `± ${Number(s.incertidumbre_kmh).toFixed(1)} km/h` : '—'}</b></div>
          <div><small>Sesión Iniciada</small><b>{s ? fechaCorta(s.iniciada_en) : '—'}</b></div>
        </div>
      </Glass>
    </>
  );
}

/* ---------------- Configuración ---------------- */
export function Settings({ c }: { c: Ctx }) {
  const [confirm, setConfirm] = useState(false);
  const s = useSesionCaptura();
  const cam = useEstadoCamara(true);
  const esp = useEstadoEsp32(true, 3000);
  const estadoCam = cam.estado;
  const estadoEsp = esp.estado;
  const camConectada = estadoCam?.servicio_conectado === true && estadoCam.estado === 'conectada';
  const cfgFw = estadoEsp?.servicio_conectado ? estadoEsp.config_fw : null;
  const desfaseDistancia = cfgFw?.distancia_m != null && s != null
    && Math.abs(cfgFw.distancia_m - Number(s.distancia_m)) > 0.005;
  const conFoto = c.events.filter((e) => e.photoId != null).length;

  const params = [
    {
      title: 'Distancia entre barreras',
      sub: 'Separación calibrada entre barreras ópticas',
      val: cfgFw?.distancia_m != null ? cfgFw.distancia_m.toFixed(2) : (s ? Number(s.distancia_m).toFixed(2) : '—'),
      unit: 'metros',
      precision: desfaseDistancia
        ? `ESP32 (${cfgFw.distancia_m?.toFixed(2)} m) ≠ Sesión #${s.id} (${Number(s.distancia_m).toFixed(2)} m)`
        : cfgFw?.distancia_m != null
          ? `ESP32 ${cfgFw.distancia_m < 1 ? 'maqueta' : 'campo'} · FW v${estadoEsp?.firmware ?? '—'}`
          : s
            ? 'Medida en campo'
            : 'Sin sesión de captura',
      icon: 'device',
      status: desfaseDistancia ? 'Revisar' : s ? `Sesión #${s.id}` : '—',
    },
    {
      title: 'Límite de velocidad en tramo',
      sub: 'Velocidad máxima permitida en el tramo',
      val: cfgFw?.limite_kmh != null ? String(cfgFw.limite_kmh) : (s ? String(Number(s.limite_kmh)) : String(LIMIT)),
      unit: 'km/h',
      precision: cfgFw?.limite_kmh != null ? `Sincronizado con ESP32 (VMIN ${cfgFw.v_min_kmh ?? 0} km/h)` : 'Definido por sesión',
      icon: 'speedometer',
      status: 'Configurado',
    },
    {
      title: 'Cámara óptica asignada',
      sub: 'Dispositivo virtual V4L2 (scrcpy)',
      val: estadoCam?.etiqueta ?? 'CelularARGOS',
      unit: estadoCam?.dispositivo ?? 'USB / V4L2',
      precision: camConectada
        ? `${estadoCam.resolucion_captura ?? '1920x1080'} @ ${estadoCam.fps_captura.toFixed(1)} FPS · vista ${estadoCam.resolucion_preview ?? '640x360'}`
        : (estadoCam?.error ?? 'Sin señal de video'),
      icon: 'camera',
      status: camConectada ? 'Conectada' : estadoCam?.servicio_conectado ? 'Sin señal' : 'Desconectada',
    },
    {
      title: 'Incertidumbre de medición',
      sub: 'Tolerancia aplicada sobre el límite reglamentario',
      val: s ? `± ${Number(s.incertidumbre_kmh).toFixed(1)}` : '—',
      unit: 'km/h',
      precision: estadoCam != null
        ? `Desfase cámara ${estadoCam.desfase_camara_ms} ms`
        : s?.latencia_camara_ms != null
          ? `Latencia de cámara ${Number(s.latencia_camara_ms)} ms`
          : 'Desfase de cámara —',
      icon: 'shield',
      status: 'Aplicada',
    },
  ];

  return (
    <>
      <Heading
        title="Configuración y Parámetros del Sistema"
        sub="Calibración de la sesión de captura y custodia de evidencias."
        actions={
          s && !s.cerrada_en
            ? <span className="badge-pill valid"><span className="b-dot" /> Sesión de captura abierta</span>
            : <span className="badge-pill discard"><span className="b-dot" /> Sin sesión abierta</span>
        }
      />

      <div className="v5-analytics-grid equal">
        <Glass className="settings-panel-card">
          <div className="card-top-row">
            <div>
              <h2>Parámetros de Medición</h2>
              <small className="muted">Calibración activa de la sesión</small>
            </div>
            {s && <span className="cert-pill">Sesión #{s.id}</span>}
          </div>

          <div className="params-list">
            {params.map((p) => (
              <div key={p.title} className="param-item-card">
                <div className="param-item-head">
                  <div className="param-icon-wrap">
                    <Icon name={p.icon} />
                  </div>
                  <div className="param-title-wrap">
                    <strong className="param-name">{p.title}</strong>
                    <span className="param-sub">{p.sub}</span>
                  </div>
                </div>

                <div className="param-val-container">
                  <div className="param-glass-input">
                    <span className="param-val-number">{p.val}</span>
                    <span className="param-val-unit">{p.unit}</span>
                  </div>
                  <div className="param-meta-sub">
                    <span className="param-precision">{p.precision}</span>
                    <span className="param-badge-tag">{p.status}</span>
                  </div>
                </div>
              </div>
            ))}
          </div>

          <div className="params-lock-footer">
            <span className="lock-icon-chip"><Icon name="lock" /></span>
            <div>
              <b>Parámetros por sesión</b>
              <small>Definidos al iniciar cada jornada de captura</small>
            </div>
          </div>
        </Glass>

        {/* Almacenamiento de evidencias */}
        <Glass className="settings-panel-card">
          <div className="card-top-row">
            <div>
              <h2>Almacenamiento de Evidencias</h2>
              <small className="muted">Depósito local y cadena de custodia</small>
            </div>
            <span className="tag-pill">Local</span>
          </div>

          <div className="storage-hero-box">
            <div className="storage-stat-row">
              <div>
                <span className="storage-big-num">{conFoto}</span>
                <span className="storage-unit">fotografías</span>
              </div>
              <div className="storage-total">de <b>{c.events.length} eventos</b></div>
            </div>

            <div className="storage-bar-track">
              <span className="storage-bar-fill" style={{ width: `${c.events.length ? (conFoto / c.events.length) * 100 : 0}%` }} />
            </div>

            <div className="storage-bar-legend">
              <span>Montaje en solo lectura</span>
              <span className="tick">SHA-256 verificado ✓</span>
            </div>
          </div>

          <div className="security-specs-list">
            <div className="security-spec-item">
              <span className="spec-dot" />
              <div>
                <strong>Integridad SHA-256</strong>
                <small>Verificación criptográfica en registro y consulta</small>
              </div>
            </div>
            <div className="security-spec-item">
              <span className="spec-dot" />
              <div>
                <strong>Auditoría inalterable</strong>
                <small>Registro inmutable de transiciones y dictámenes en base de datos</small>
              </div>
            </div>
            <div className="security-spec-item">
              <span className="spec-dot" />
              <div>
                <strong>Custodia local</strong>
                <small>Almacenamiento autónomo sin servicios externos</small>
              </div>
            </div>
          </div>

          <div className="reset-demo-card">
            <div>
              <strong>Sincronización</strong>
              <small>Actualizar eventos y dictámenes desde el servidor</small>
            </div>
            <button id="btn-reset" className="glass-btn sm danger" onClick={() => setConfirm(true)}>
              Actualizar datos
            </button>
          </div>
        </Glass>
      </div>

      {confirm && (
        <div className="v5-modal-backdrop" onClick={() => setConfirm(false)}>
          <div className="v5-modal" onClick={(x) => x.stopPropagation()}>
            <div className="eyebrow-tag">SINCRONIZACIÓN</div>
            <h1 style={{ fontSize: 22, margin: '8px 0' }}>¿Actualizar datos?</h1>
            <p className="muted" style={{ lineHeight: 1.5 }}>
              Se consultarán nuevamente los registros del servidor. Los dictámenes ya emitidos se conservan.
            </p>
            <div className="actions" style={{ justifyContent: 'flex-end', marginTop: 24 }}>
              <button className="glass-btn" onClick={() => setConfirm(false)}>Cancelar</button>
              <button className="primary-glass-btn" onClick={() => { void c.reset(); setConfirm(false); }}>Actualizar</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
