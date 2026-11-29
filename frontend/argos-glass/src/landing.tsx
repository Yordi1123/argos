import { useEffect, useState } from 'react';
import { DEMO_EVENT } from './data';
import { Glass, Icon, Road } from './components';
import './landing.css';

const NAV = [
  ['como-funciona', 'Cómo funciona'],
  ['decisiones', 'Decisiones'],
  ['garantias', 'Garantías'],
  ['tecnologia', 'Tecnología'],
] as const;

const STEPS = [
  {
    icon: 'speedometer',
    title: 'Medición por barreras',
    desc: 'Dos barreras láser sincronizadas con precisión de microsegundos determinan la velocidad a partir de la distancia calibrada del tramo.',
  },
  {
    icon: 'camera',
    title: 'Evidencia verificable',
    desc: 'La fotografía del vehículo se almacena y asocia a su huella criptográfica SHA-256 antes del registro del evento.',
  },
  {
    icon: 'cpu',
    title: 'Reconocimiento de placa',
    desc: 'El módulo de visión propone una lectura candidata y su nivel de confianza para priorizar la atención.',
  },
  {
    icon: 'shield',
    title: 'Dictamen humano',
    desc: 'Un revisor autorizado evalúa la evidencia y confirma, corrige o descarta el registro.',
  },
];

const DECISIONS = [
  {
    tag: 'D1 · Punto de control',
    title: 'Validación de umbral',
    desc: 'Solo se registran mediciones que superan el límite establecido más el margen de incertidumbre calibrado para la jornada.',
  },
  {
    tag: 'D2 · Priorización',
    title: 'Ordenamiento de cola',
    desc: 'Prioriza la atención combinando confianza de lectura y exceso sobre el límite, sin emitir dictamen automático.',
  },
  {
    tag: 'Decisión final',
    title: 'Validación humana',
    desc: 'Únicamente personal con rol de revisor o administrador puede confirmar o descartar eventos. Cada acción queda firmada en auditoría.',
    highlight: true,
  },
];

const GUARANTEES = [
  { icon: 'camera', title: 'Evidencia previa al registro', desc: 'El servidor comprueba la existencia física del archivo antes de admitir cada evento.' },
  { icon: 'hash', title: 'Integridad criptográfica', desc: 'Verificación SHA-256 tanto en el registro inicial como en cada consulta posterior.' },
  { icon: 'check', title: 'Idempotencia de envío', desc: 'Identificadores únicos por evento que impiden duplicados ante reintentos de red.' },
  { icon: 'signal', title: 'Continuidad operativa', desc: 'Respaldo local en el punto de control para sincronización diferida ante cortes de enlace.' },
  { icon: 'events', title: 'Auditoría inmutable', desc: 'Restricción a nivel de base de datos que impide modificar o eliminar el historial de acciones.' },
  { icon: 'shield', title: 'Control de estados', desc: 'Máquina de estados estricta con cierre definitivo tras la emisión del dictamen.' },
];

const STACK = [
  { name: 'ESP32', role: 'Sincronización óptica' },
  { name: 'Cámara IP', role: 'Captura RTSP' },
  { name: 'YOLOv11s + OCR', role: 'Reconocimiento LPR' },
  { name: 'FastAPI', role: 'API y control de estados' },
  { name: 'PostgreSQL 16', role: 'Datos y auditoría' },
  { name: 'React + TypeScript', role: 'Panel operativo' },
];

const FLOW = ['Captura', 'En cola', 'Análisis LPR', 'Revisión', 'Dictamen'];

/** Video del punto de control. Sin video (error de carga) se muestra la ilustración animada. */
function VideoPuntoControl() {
  const [falla, setFalla] = useState(false);
  // Respeta "reducir movimiento" del sistema: no se reproduce solo, se ofrece con controles.
  const [quieto] = useState(() => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false);
  if (falla) return <Road ev={DEMO_EVENT} />;
  return (
    <video
      className="lp-frame-video"
      src="/punto-control.mp4"
      poster="/punto-control.webp"
      autoPlay={!quieto}
      controls={quieto}
      muted
      loop
      playsInline
      preload={quieto ? 'none' : 'auto'}
      aria-label="Video ilustrativo: vehículos circulando por una vía"
      onError={() => setFalla(true)}
    />
  );
}

export function Landing({ onEnter }: { onEnter: () => void }) {
  const [scrolled, setScrolled] = useState(false);
  const [menu, setMenu] = useState(false);

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 12);
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  const goTo = (id: string) => {
    setMenu(false);
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <div className="lp">
      {/* ---------------- Navegación ---------------- */}
      <header className={`lp-nav ${scrolled ? 'scrolled' : ''}`}>
        <div className="lp-nav-inner">
          <button className="lp-brand" onClick={() => window.scrollTo({ top: 0, behavior: 'smooth' })} aria-label="Ir al inicio">
            <span className="brand-badge-icon"><img src="/argos-symbol.png" alt="" className="brand-logo-img" /></span>
            <span className="lp-brand-text">ARGOS</span>
          </button>

          <nav className={`lp-links ${menu ? 'open' : ''}`} aria-label="Secciones">
            {NAV.map(([id, label]) => (
              <button key={id} onClick={() => goTo(id)}>{label}</button>
            ))}
            <button className="primary-glass-btn lp-links-cta" onClick={onEnter}>Ingresar al panel</button>
          </nav>

          <div className="lp-nav-actions">
            <button className="primary-glass-btn" onClick={onEnter}>
              Ingresar <Icon name="arrow" />
            </button>
            <button className="lp-burger" aria-label="Menú" aria-expanded={menu} onClick={() => setMenu(!menu)}>☰</button>
          </div>
        </div>
      </header>

      <main>
        {/* ---------------- Hero ---------------- */}
        <section className="lp-hero lp-wrap">
          <div className="lp-hero-copy">
            <span className="lp-chip"><span className="live-dot-pulse" /> Monitoreo y Control Vial · Nuevo Chimbote</span>
            <h1>
              Una mirada precisa.<br />
              <span className="lp-grad">Una decisión siempre humana.</span>
            </h1>
            <p className="lp-lead">
              ARGOS detecta excesos de velocidad mediante barreras ópticas, resguarda evidencia fotográfica
              verificable y asiste la lectura de placas para la validación final por personal autorizado.
            </p>
            <div className="lp-hero-ctas">
              <button className="primary-glass-btn lp-btn-lg" onClick={onEnter}>
                Ingresar al panel <Icon name="arrow" />
              </button>
              <button className="glass-btn lp-btn-lg" onClick={() => goTo('como-funciona')}>
                Conocer el sistema
              </button>
            </div>
            <ul className="lp-hero-points">
              <li><Icon name="check" /> Evidencia verificada con SHA-256</li>
              <li><Icon name="check" /> Registro de auditoría inalterable</li>
              <li><Icon name="check" /> Operación autónoma en punto de control</li>
            </ul>
          </div>

          <div className="lp-hero-visual">
            <Glass className="lp-hero-frame">
              <div className="lp-frame-bar">
                <span className="lp-dots"><i /><i /><i /></span>
                <span>Vista ilustrativa · Punto de control</span>
              </div>
              <div className="lp-frame-img">
                <VideoPuntoControl />
              </div>
            </Glass>
            <div className="lp-float lp-float-a">
              <Icon name="speedometer" />
              <div><small>Medición</small><b>Barrera 1 → 2</b></div>
            </div>
            <div className="lp-float lp-float-b">
              <Icon name="hash" />
              <div><small>Integridad</small><b>SHA-256 verificado</b></div>
            </div>
            <div className="lp-float lp-float-c">
              <Icon name="shield" />
              <div><small>Dictamen</small><b>Revisor humano</b></div>
            </div>
          </div>
        </section>

        {/* ---------------- Franja de hechos ---------------- */}
        <section className="lp-wrap">
          <Glass className="lp-facts">
            <div><b>2</b><span>barreras láser sincronizadas por ESP32</span></div>
            <div><b>µs</b><span>resolución del tiempo de cruce</span></div>
            <div><b>3</b><span>intentos de análisis antes de marcar incierto</span></div>
            <div><b>100 %</b><span>de los dictámenes tomados por una persona</span></div>
          </Glass>
        </section>

        {/* ---------------- Cómo funciona ---------------- */}
        <section id="como-funciona" className="lp-section lp-wrap">
          <SectionHead eyebrow="Cómo funciona" title="Del cruce del vehículo al dictamen" sub="Cuatro etapas, cada una registrada en la auditoría del evento." />
          <div className="lp-steps">
            {STEPS.map((s, i) => (
              <Glass key={s.title} className="lp-step">
                <div className="lp-step-top">
                  <span className="lp-step-icon"><Icon name={s.icon} /></span>
                  <span className="lp-step-num">0{i + 1}</span>
                </div>
                <h3>{s.title}</h3>
                <p>{s.desc}</p>
              </Glass>
            ))}
          </div>
          <div className="lp-flow" aria-label="Ciclo de vida de un evento">
            {FLOW.map((f, i) => (
              <span key={f} className="lp-flow-item">
                <code>{f}</code>
                {i < FLOW.length - 1 && <span className="lp-flow-arrow">→</span>}
              </span>
            ))}
          </div>
        </section>

        {/* ---------------- Capas de decisión ---------------- */}
        <section id="decisiones" className="lp-section lp-wrap">
          <SectionHead eyebrow="Capas de decisión" title="La tecnología filtra y ordena. La persona decide." sub="Ninguna regla automática confirma una infracción." />
          <div className="lp-decisions">
            {DECISIONS.map((d) => (
              <Glass key={d.tag} className={`lp-decision ${d.highlight ? 'highlight' : ''}`}>
                <span className="lp-tag">{d.tag}</span>
                <h3>{d.title}</h3>
                <p>{d.desc}</p>
              </Glass>
            ))}
          </div>
        </section>

        {/* ---------------- Garantías ---------------- */}
        <section id="garantias" className="lp-section lp-wrap">
          <SectionHead eyebrow="Trazabilidad" title="Garantías integradas en el diseño" sub="Controles de integridad y trazabilidad aplicados de forma automática." />
          <div className="lp-guarantees">
            {GUARANTEES.map((g) => (
              <Glass key={g.title} className="lp-guarantee">
                <span className="lp-g-icon"><Icon name={g.icon} /></span>
                <div>
                  <h3>{g.title}</h3>
                  <p>{g.desc}</p>
                </div>
              </Glass>
            ))}
          </div>
        </section>

        {/* ---------------- Tecnología ---------------- */}
        <section id="tecnologia" className="lp-section lp-wrap">
          <div className="lp-tech">
            <div>
              <SectionHead eyebrow="Tecnología" title="Arquitectura local y autónoma" sub="Procesamiento local en el punto de control con captura directa de baja latencia e independencia de servicios en la nube." left />
              <div className="lp-privacy">
                <Icon name="shield" />
                <p>
                  Las evidencias permanecen bajo custodia local en modo de solo lectura.
                  El tratamiento de datos personales se rige por la <b>Ley N.° 29733</b>.
                </p>
              </div>
            </div>
            <Glass className="lp-stack">
              {STACK.map((s) => (
                <div key={s.name} className="lp-stack-item">
                  <b>{s.name}</b>
                  <span>{s.role}</span>
                </div>
              ))}
            </Glass>
          </div>
        </section>

        {/* ---------------- Llamado final ---------------- */}
        <section className="lp-section lp-wrap">
          <Glass className="lp-cta">
            <div>
              <h2>Acceso al panel operativo</h2>
              <p>Ingrese con su cuenta autorizada para consultar evidencias, atender la cola priorizada y registrar dictámenes.</p>
            </div>
            <button className="primary-glass-btn lp-btn-lg" onClick={onEnter}>
              Ingresar al panel <Icon name="arrow" />
            </button>
          </Glass>
        </section>
      </main>

      <footer className="lp-footer lp-wrap">
        <div className="lp-footer-brand">
          <span className="brand-badge-icon"><img src="/argos-symbol.png" alt="" className="brand-logo-img" /></span>
          <div>
            <b>ARGOS</b>
            <small>Sistema de detección y revisión vial</small>
          </div>
        </div>
        <div className="lp-footer-links">
          {NAV.map(([id, label]) => (
            <button key={id} onClick={() => goTo(id)}>{label}</button>
          ))}
        </div>
        <small className="lp-footer-note">
          ARGOS v{__APP_VERSION__} · Universidad Nacional del Santa · Nuevo Chimbote, 2026
        </small>
      </footer>
    </div>
  );
}

function SectionHead({ eyebrow, title, sub, left = false }: { eyebrow: string; title: string; sub: string; left?: boolean }) {
  return (
    <div className={`lp-head ${left ? 'left' : ''}`}>
      <span className="lp-eyebrow">{eyebrow}</span>
      <h2>{title}</h2>
      <p>{sub}</p>
    </div>
  );
}
