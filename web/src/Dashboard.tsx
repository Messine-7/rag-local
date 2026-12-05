// Supervision (phase 8.4, admins) : état du système en direct (GPU, processeur, mémoire,
// modèles chargés et leur place GPU / processeur, services, file d'attente), bilan des
// questions sur une période (nombre, échecs, durées, étapes, modes, utilisateurs), dernières
// erreurs et tentatives interdites avec l'identifiant de leur auteur.
//
// État du système : relu toutes les 5 s ; les courbes « en direct » gardent les 5 dernières
// minutes dans le navigateur. Bilan des questions : relu toutes les 30 s.

import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, getQuestionsReport, getSystem } from "./api";
import Hologramme from "./Hologramme";
import type { Alert, QuestionsReport, SeriesPoint, SystemSnapshot } from "./types";

const SYSTEM_EVERY_MS = 5000;
const REPORT_EVERY_MS = 30000;
const LIVE_SAMPLES = 60; // 5 minutes à 5 s

const PERIODS = [
  { hours: 24, label: "24 h" },
  { hours: 24 * 7, label: "7 jours" },
  { hours: 24 * 30, label: "30 jours" },
] as const;

// Couleurs des séries (palette validée : écarts suffisants, y compris pour les daltonismes) ;
// le texte reste à l'encre, jamais à la couleur de la série
const SERIE = { ok: "#257de0", failed: "#f47230", cancelled: "#00b894" };
const STEP_LABEL: Record<string, string> = {
  queue_wait: "Attente dans la file",
  route: "Aiguillage",
  rewrite: "Reformulation",
  embed: "Embedding",
  search: "Recherche",
  schema: "Schéma SQL",
  sql_generate: "Écriture du SQL",
  sql_execute: "Exécution du SQL",
  prepare: "Préparation (total)",
  first_token: "Premier mot",
  generate: "Écriture de la réponse",
  save: "Enregistrement",
  total: "Total",
};
const STEP_ORDER = Object.keys(STEP_LABEL);
const MODE_LABEL: Record<string, string> = {
  rag: "Documents",
  sql: "Base métier",
  blocked: "Refusées",
  "—": "Avant la préparation",
};
const KIND_LABEL: Record<string, string> = {
  injection: "Injection de consignes",
  modification: "Modification des données",
  sql_write: "SQL de modification",
  sql_forbidden: "Fonction SQL interdite",
  sql_denied: "Accès refusé (base)",
  forbidden: "Action réservée",
};

// --- Formats ------------------------------------------------------------------------------

const nf = new Intl.NumberFormat("fr-FR");
const fmt = (n: number | null | undefined, digits = 0) =>
  n === null || n === undefined
    ? "—"
    : new Intl.NumberFormat("fr-FR", { maximumFractionDigits: digits }).format(n);

function duration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${fmt(ms / 1000, ms < 10000 ? 1 : 0)} s`;
  return `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`;
}

function uptime(s: number): string {
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  return `${Math.floor(s / 86400)} j ${Math.floor((s % 86400) / 3600)} h`;
}

const dateTime = (iso: string) =>
  new Date(iso).toLocaleString("fr-FR", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });

function bucketLabel(t: number, bucket: "hour" | "day", long = false): string {
  const d = new Date(t);
  if (bucket === "hour") {
    const h = `${d.getHours()} h`;
    return long ? `${d.toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit" })}, ${h}` : h;
  }
  return d.toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit" });
}

/** Toutes les périodes de la fenêtre, vides comprises (une période sans question compte). */
export function fillSeries(report: QuestionsReport, now = Date.now()): (SeriesPoint & { ms: number })[] {
  const step = report.bucket === "hour" ? 3600_000 : 86400_000;
  const byTime = new Map(report.series.map((p) => [new Date(p.t).getTime(), p]));
  const start = Math.floor(new Date(report.since).getTime() / step) * step;
  const out: (SeriesPoint & { ms: number })[] = [];
  for (let t = start; t <= now; t += step) {
    const p = byTime.get(t);
    out.push(
      p
        ? { ...p, ms: t }
        : { t: new Date(t).toISOString(), ms: t, ok: 0, failed: 0, cancelled: 0, flagged: 0, p50_ms: null, p95_ms: null },
    );
  }
  return out;
}

/** Graduations « rondes » de 0 à max (au moins max). */
export function niceTicks(max: number, count = 4): number[] {
  if (max <= 0) return [0, 1];
  const raw = max / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const ticks = [];
  for (let v = 0; v < max + step * 0.999; v += step) ticks.push(Math.round(v * 1000) / 1000);
  return ticks;
}

// --- Petits composants --------------------------------------------------------------------

function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(600);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

const STATUS_ICON: Record<Alert["level"], string> = { critical: "⛔", warning: "⚠", info: "ℹ" };
const STATUS_LABEL: Record<Alert["level"], string> = {
  critical: "Critique",
  warning: "Attention",
  info: "Info",
};

function Card({ title, children, wide }: { title: string; children: ReactNode; wide?: boolean }) {
  return (
    <section className={wide ? "dash-card wide" : "dash-card"}>
      <h3>{title}</h3>
      {children}
    </section>
  );
}

function Stat({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="dash-stat">
      <span className="dash-stat-value">{value}</span>
      <span className="dash-stat-label">{label}</span>
      {sub && <span className="dash-stat-sub">{sub}</span>}
    </div>
  );
}

/** Jauge horizontale (part d'un total) : piste en creux, remplissage en acier. */
function Meter({ value, max, label }: { value: number | null | undefined; max: number; label: string }) {
  const share = value === null || value === undefined || max <= 0 ? 0 : Math.min(1, value / max);
  return (
    <div
      className={share > 0.9 ? "dash-meter high" : "dash-meter"}
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={value ?? undefined}
    >
      <span style={{ width: `${share * 100}%` }} />
    </div>
  );
}

function Status({ ok, children }: { ok: boolean; children: ReactNode }) {
  return (
    <span className={ok ? "dash-status ok" : "dash-status bad"}>
      <span aria-hidden>{ok ? "●" : "✕"}</span> {children}
    </span>
  );
}

/** Courbe en direct (une série, 0 à 100 %) : pas de légende, le titre la nomme. */
function Sparkline({ values, label }: { values: (number | null)[]; label: string }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const height = 56;
  const n = LIVE_SAMPLES;
  const x = (i: number) => 2 + ((width - 4) * (i + n - values.length)) / (n - 1);
  const y = (v: number) => 4 + (height - 8) * (1 - Math.min(100, Math.max(0, v)) / 100);
  const points = values
    .map((v, i) => (v === null ? null : `${x(i).toFixed(1)},${y(v).toFixed(1)}`))
    .filter(Boolean)
    .join(" ");
  const last = [...values].reverse().find((v) => v !== null) ?? null;
  const shown = hover !== null ? values[hover] : last;
  return (
    <div className="dash-spark" ref={ref}>
      <div className="dash-spark-head">
        <span>{label}</span>
        <strong>{shown === null || shown === undefined ? "—" : `${fmt(shown)} %`}</strong>
      </div>
      <svg
        width={width}
        height={height}
        role="img"
        aria-label={`${label}, 5 dernières minutes`}
        onPointerMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          const i = Math.round(((e.clientX - rect.left - 2) / (width - 4)) * (n - 1)) - (n - values.length);
          setHover(i >= 0 && i < values.length ? i : null);
        }}
        onPointerLeave={() => setHover(null)}
      >
        <line x1={0} x2={width} y1={y(0)} y2={y(0)} className="dash-grid" />
        <line x1={0} x2={width} y1={y(100)} y2={y(100)} className="dash-grid" />
        {points && (
          <>
            <polygon
              points={`${points} ${x(values.length - 1).toFixed(1)},${y(0)} ${x(values.findIndex((v) => v !== null)).toFixed(1)},${y(0)}`}
              fill={SERIE.ok}
              opacity={0.1}
            />
            <polyline points={points} fill="none" stroke={SERIE.ok} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          </>
        )}
        {hover !== null && values[hover] !== null && (
          <>
            <line x1={x(hover)} x2={x(hover)} y1={0} y2={height} className="dash-crosshair" />
            <circle cx={x(hover)} cy={y(values[hover] as number)} r={4} fill={SERIE.ok} stroke="#faf9f8" strokeWidth={2} />
          </>
        )}
      </svg>
    </div>
  );
}

interface Tip {
  x: number;
  y: number;
  title: string;
  rows: { color: string; label: string; value: string }[];
}

function Tooltip({ tip }: { tip: Tip | null }) {
  if (!tip) return null;
  return (
    <div className="dash-tip" style={{ left: tip.x, top: tip.y }} role="status">
      <div className="dash-tip-title">{tip.title}</div>
      {tip.rows.map((r) => (
        <div key={r.label} className="dash-tip-row">
          <span className="dash-tip-key" style={{ background: r.color }} aria-hidden />
          <strong>{r.value}</strong>
          <span>{r.label}</span>
        </div>
      ))}
    </div>
  );
}

function Legend({ items, line }: { items: { color: string; label: string }[]; line?: boolean }) {
  return (
    <div className="dash-legend">
      {items.map((i) => (
        <span key={i.label}>
          <span className={line ? "dash-legend-line" : "dash-legend-box"} style={{ background: i.color }} aria-hidden />
          {i.label}
        </span>
      ))}
    </div>
  );
}

const MARGIN = { top: 10, right: 12, bottom: 24, left: 44 };

/** Questions par période : colonnes empilées réussies / échecs / annulées. */
function VolumeChart({ points, bucket }: { points: ReturnType<typeof fillSeries>; bucket: "hour" | "day" }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [tip, setTip] = useState<Tip | null>(null);
  const height = 190;
  const inner = { w: Math.max(10, width - MARGIN.left - MARGIN.right), h: height - MARGIN.top - MARGIN.bottom };
  const max = Math.max(1, ...points.map((p) => p.ok + p.failed + p.cancelled));
  const ticks = niceTicks(max);
  const top = ticks[ticks.length - 1];
  const band = inner.w / Math.max(1, points.length);
  const barW = Math.max(2, Math.min(24, band - 2));
  const y = (v: number) => MARGIN.top + inner.h * (1 - v / top);
  const every = Math.ceil(points.length / Math.max(1, Math.floor(inner.w / 56)));
  const layers = [
    { key: "ok", label: "Réussies", color: SERIE.ok },
    { key: "failed", label: "Échecs", color: SERIE.failed },
    { key: "cancelled", label: "Annulées", color: SERIE.cancelled },
  ] as const;

  return (
    <div className="dash-chart" ref={ref}>
      <Legend items={layers.map((l) => ({ color: l.color, label: l.label }))} />
      <svg width={width} height={height} role="img" aria-label="Questions par période, réussies, échecs et annulées">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={MARGIN.left} x2={width - MARGIN.right} y1={y(t)} y2={y(t)} className="dash-grid" />
            <text x={MARGIN.left - 8} y={y(t)} className="dash-axis" textAnchor="end" dominantBaseline="middle">
              {nf.format(t)}
            </text>
          </g>
        ))}
        {points.map((p, i) => {
          const cx = MARGIN.left + band * i + band / 2;
          let base = 0;
          const total = p.ok + p.failed + p.cancelled;
          const segments = layers
            .map((l) => ({ ...l, value: p[l.key] }))
            .filter((s) => s.value > 0)
            .map((s, k, all) => {
              const y0 = y(base);
              base += s.value;
              const y1 = y(base);
              const isTop = k === all.length - 1;
              const h = Math.max(1, y0 - y1 - (k > 0 ? 2 : 0)); // 2 px d'écart entre segments
              const yTop = y1;
              const r = isTop ? Math.min(4, h / 2, barW / 2) : 0;
              const x0 = cx - barW / 2;
              // Bout arrondi en haut seulement, carré sur la ligne de base
              const d = `M${x0},${yTop + h} V${yTop + r} Q${x0},${yTop} ${x0 + r},${yTop} H${x0 + barW - r} Q${x0 + barW},${yTop} ${x0 + barW},${yTop + r} V${yTop + h} Z`;
              return <path key={s.key} d={d} fill={s.color} />;
            });
          return (
            <g
              key={p.ms}
              tabIndex={total ? 0 : -1}
              className="dash-hit"
              onPointerMove={(e) => {
                const rect = ref.current!.getBoundingClientRect();
                setTip({
                  x: e.clientX - rect.left,
                  y: e.clientY - rect.top,
                  title: bucketLabel(p.ms, bucket, true),
                  rows: [
                    ...layers.map((l) => ({ color: l.color, label: l.label, value: nf.format(p[l.key]) })),
                    ...(p.flagged ? [{ color: "#dc3c3d", label: "dont signalées", value: nf.format(p.flagged) }] : []),
                  ],
                });
              }}
              onFocus={() =>
                setTip({
                  x: cx,
                  y: y(total) - 8,
                  title: bucketLabel(p.ms, bucket, true),
                  rows: layers.map((l) => ({ color: l.color, label: l.label, value: nf.format(p[l.key]) })),
                })
              }
              onPointerLeave={() => setTip(null)}
              onBlur={() => setTip(null)}
            >
              <rect x={cx - band / 2} y={MARGIN.top} width={band} height={inner.h} fill="transparent" />
              {segments}
            </g>
          );
        })}
        <line x1={MARGIN.left} x2={width - MARGIN.right} y1={y(0)} y2={y(0)} className="dash-baseline" />
        {points.map((p, i) =>
          i % every === 0 ? (
            <text key={p.ms} x={MARGIN.left + band * i + band / 2} y={height - 6} className="dash-axis" textAnchor="middle">
              {bucketLabel(p.ms, bucket)}
            </text>
          ) : null,
        )}
      </svg>
      <Tooltip tip={tip} />
    </div>
  );
}

/** Durée des réponses réussies par période : médiane et p95 (une seule échelle, en s). */
function LatencyChart({ points, bucket }: { points: ReturnType<typeof fillSeries>; bucket: "hour" | "day" }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const height = 190;
  const inner = { w: Math.max(10, width - MARGIN.left - MARGIN.right), h: height - MARGIN.top - MARGIN.bottom };
  const max = Math.max(1, ...points.map((p) => (p.p95_ms ?? 0) / 1000));
  const ticks = niceTicks(max);
  const top = ticks[ticks.length - 1];
  const band = inner.w / Math.max(1, points.length);
  const x = (i: number) => MARGIN.left + band * i + band / 2;
  const y = (s: number) => MARGIN.top + inner.h * (1 - s / top);
  const every = Math.ceil(points.length / Math.max(1, Math.floor(inner.w / 56)));
  const lines = [
    { key: "p50_ms", label: "Médiane", color: SERIE.ok },
    { key: "p95_ms", label: "95 % des questions sous", color: SERIE.failed },
  ] as const;
  // Une ligne coupée là où il n'y a pas de question
  const path = (key: "p50_ms" | "p95_ms") => {
    let d = "";
    let open = false;
    points.forEach((p, i) => {
      const v = p[key];
      if (v === null) {
        open = false;
        return;
      }
      d += `${open ? "L" : "M"}${x(i).toFixed(1)},${y(v / 1000).toFixed(1)}`;
      open = true;
    });
    return d;
  };
  const p = hover !== null ? points[hover] : null;

  return (
    <div className="dash-chart" ref={ref}>
      <Legend items={lines.map((l) => ({ color: l.color, label: l.label }))} line />
      <svg
        width={width}
        height={height}
        role="img"
        aria-label="Durée des réponses réussies par période, médiane et 95e centile, en secondes"
        onPointerMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          const i = Math.floor((e.clientX - rect.left - MARGIN.left) / band);
          setHover(i >= 0 && i < points.length ? i : null);
        }}
        onPointerLeave={() => setHover(null)}
      >
        {ticks.map((t) => (
          <g key={t}>
            <line x1={MARGIN.left} x2={width - MARGIN.right} y1={y(t)} y2={y(t)} className="dash-grid" />
            <text x={MARGIN.left - 8} y={y(t)} className="dash-axis" textAnchor="end" dominantBaseline="middle">
              {fmt(t, 1)} s
            </text>
          </g>
        ))}
        {hover !== null && <line x1={x(hover)} x2={x(hover)} y1={MARGIN.top} y2={MARGIN.top + inner.h} className="dash-crosshair" />}
        {lines.map((l) => (
          <path key={l.key} d={path(l.key)} fill="none" stroke={l.color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        ))}
        {/* Points isolés (une seule période avec des questions) : visibles quand même */}
        {lines.map((l) =>
          points.map((pt, i) => {
            const v = pt[l.key];
            const alone = v !== null && points[i - 1]?.[l.key] == null && points[i + 1]?.[l.key] == null;
            return alone || (hover === i && v !== null) ? (
              <circle key={`${l.key}${i}`} cx={x(i)} cy={y((v as number) / 1000)} r={4} fill={l.color} stroke="#faf9f8" strokeWidth={2} />
            ) : null;
          }),
        )}
        {points.map((pt, i) =>
          i % every === 0 ? (
            <text key={pt.ms} x={x(i)} y={height - 6} className="dash-axis" textAnchor="middle">
              {bucketLabel(pt.ms, bucket)}
            </text>
          ) : null,
        )}
      </svg>
      {p && hover !== null && (
        <Tooltip
          tip={{
            x: x(hover),
            y: MARGIN.top,
            title: bucketLabel(p.ms, bucket, true),
            rows: lines.map((l) => ({ color: l.color, label: l.label, value: duration(p[l.key]) })),
          }}
        />
      )}
    </div>
  );
}

// --- Page ---------------------------------------------------------------------------------

export default function Dashboard({ onUnauthorized }: { onUnauthorized: () => void }) {
  const [hours, setHours] = useState<number>(24);
  const [system, setSystem] = useState<SystemSnapshot | null>(null);
  const [report, setReport] = useState<QuestionsReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [live, setLive] = useState<{ gpu: (number | null)[]; cpu: (number | null)[]; vram: (number | null)[] }>({
    gpu: [],
    cpu: [],
    vram: [],
  });
  const [showTable, setShowTable] = useState(false);

  const failed = useCallback(
    (e: unknown) => {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (e instanceof ApiError && e.status === 401) onUnauthorized();
      else setError(e instanceof Error ? e.message : String(e));
    },
    [onUnauthorized],
  );

  // État du système, toutes les 5 s ; échantillons gardés pour les courbes en direct
  useEffect(() => {
    let controller = new AbortController();
    const load = () => {
      controller.abort();
      controller = new AbortController();
      getSystem(controller.signal)
        .then((s) => {
          setSystem(s);
          setError(null);
          const push = (list: (number | null)[], v: number | null) => [...list, v].slice(-LIVE_SAMPLES);
          const g = s.gpu;
          const vram = g?.memory_used_mb != null && g.memory_total_mb ? (100 * g.memory_used_mb) / g.memory_total_mb : null;
          setLive((l) => ({
            gpu: push(l.gpu, g?.utilization_pct ?? null),
            cpu: push(l.cpu, s.host?.cpu_pct ?? null),
            vram: push(l.vram, vram),
          }));
        })
        .catch(failed);
    };
    load();
    const timer = window.setInterval(load, SYSTEM_EVERY_MS);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [failed]);

  // Bilan des questions : à l'ouverture, au changement de période, puis toutes les 30 s
  useEffect(() => {
    let controller = new AbortController();
    const load = () => {
      controller.abort();
      controller = new AbortController();
      setLoading(true);
      getQuestionsReport(hours, controller.signal)
        .then((r) => {
          setReport(r);
          setLoading(false);
        })
        .catch((e) => {
          setLoading(false);
          failed(e);
        });
    };
    load();
    const timer = window.setInterval(load, REPORT_EVERY_MS);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [hours, failed]);

  const points = useMemo(() => (report ? fillSeries(report) : []), [report]);
  const steps = useMemo(
    () =>
      [...(report?.steps ?? [])]
        .filter((s) => STEP_LABEL[s.step])
        .sort((a, b) => STEP_ORDER.indexOf(a.step) - STEP_ORDER.indexOf(b.step)),
    [report],
  );
  const maxStep = Math.max(1, ...steps.map((s) => s.p95_ms));
  const t = report?.totals;
  const recentFlag = report?.security[0];
  const flaggedRecently = recentFlag ? Date.now() - new Date(recentFlag.at).getTime() < 3600_000 : false;

  return (
    <section className="dash" aria-busy={loading}>
      <div className="dash-filters">
        <div className="segmented" role="radiogroup" aria-label="Période">
          {PERIODS.map((p) => (
            <button
              key={p.hours}
              role="radio"
              aria-checked={hours === p.hours}
              className={hours === p.hours ? "on" : ""}
              onClick={() => setHours(p.hours)}
            >
              {p.label}
            </button>
          ))}
        </div>
        <span className="muted">
          {system ? `Mis à jour à ${new Date(system.at).toLocaleTimeString("fr-FR")}` : "Chargement…"}
        </span>
      </div>

      {error && <p className="error">{error}</p>}

      {system && system.alerts.length > 0 && (
        <ul className="dash-alerts">
          {system.alerts.map((a) => (
            <li key={a.text} className={`dash-alert ${a.level}`}>
              <span aria-hidden>{STATUS_ICON[a.level]}</span>
              <strong>{STATUS_LABEL[a.level]}</strong> {a.text}
            </li>
          ))}
        </ul>
      )}

      <h2 className="dash-title">Système, en direct</h2>
      <div className="dash-grid-cards">
        <Card title="Carte graphique">
          {system?.gpu && !system.gpu.error ? (
            <>
              <p className="dash-sub">
                {system.gpu.name} · pilote {system.gpu.driver}
              </p>
              <Sparkline values={live.gpu} label="Utilisation" />
              <div className="dash-row">
                <span>Mémoire</span>
                <strong>
                  {fmt((system.gpu.memory_used_mb ?? 0) / 1024, 1)} / {fmt((system.gpu.memory_total_mb ?? 0) / 1024, 0)} Go
                </strong>
              </div>
              <Meter value={system.gpu.memory_used_mb} max={system.gpu.memory_total_mb ?? 1} label="Mémoire du GPU" />
              <div className="dash-row">
                <span>Température</span>
                <strong>{fmt(system.gpu.temperature_c)} °C</strong>
              </div>
              <div className="dash-row">
                <span>Consommation</span>
                <strong>
                  {fmt(system.gpu.power_w)} / {fmt(system.gpu.power_limit_w)} W
                </strong>
              </div>
            </>
          ) : (
            <p className="muted">{system?.gpu?.error ?? "GPU non visible depuis l'API."}</p>
          )}
        </Card>

        <Card title="Modèles chargés">
          {system && !system.ollama.ok && <Status ok={false}>Serveur de modèles injoignable</Status>}
          {system?.ollama.models.length === 0 && system.ollama.ok && (
            <p className="muted">Aucun modèle en mémoire (chargé à la première question).</p>
          )}
          <ul className="dash-models">
            {system?.ollama.models.map((m) => (
              <li key={m.name}>
                <span className="dash-model-name">{m.name}</span>
                <Status ok={m.gpu_pct === 100}>
                  {m.gpu_pct === 100 ? "GPU" : m.gpu_pct === 0 ? "Processeur" : `${m.gpu_pct} % GPU`}
                </Status>
                <span className="dash-sub">
                  {fmt(m.size_mb / 1024, 1)} Go · contexte {fmt(m.context)}
                </span>
              </li>
            ))}
          </ul>
          <Sparkline values={live.vram} label="Mémoire du GPU occupée" />
        </Card>

        <Card title="Machine (WSL)">
          {system?.host ? (
            <>
              <Sparkline values={live.cpu} label={`Processeur (${system.host.cpus ?? "?"} cœurs)`} />
              <div className="dash-row">
                <span>Mémoire</span>
                <strong>
                  {fmt(((system.host.memory_total_mb ?? 0) - (system.host.memory_available_mb ?? 0)) / 1024, 1)} /{" "}
                  {fmt((system.host.memory_total_mb ?? 0) / 1024, 1)} Go
                </strong>
              </div>
              <Meter
                value={(system.host.memory_total_mb ?? 0) - (system.host.memory_available_mb ?? 0)}
                max={system.host.memory_total_mb ?? 1}
                label="Mémoire de la machine"
              />
              <div className="dash-row">
                <span>Charge (1 min)</span>
                <strong>{fmt(system.host.load_1m, 2)}</strong>
              </div>
            </>
          ) : (
            <p className="muted">Mesure indisponible.</p>
          )}
        </Card>

        <Card title="Services">
          {system && (
            <>
              <div className="dash-row">
                <span>API</span>
                <Status ok>
                  {system.version.slice(0, 7)} · depuis {uptime(system.uptime_s)}
                </Status>
              </div>
              <div className="dash-row">
                <span>Base</span>
                <Status ok={system.database.ok}>{fmt(system.database.latency_ms, 1)} ms</Status>
              </div>
              <div className="dash-row">
                <span>Modèles (Ollama)</span>
                <Status ok={system.ollama.ok}>{system.ollama.ok ? "en marche" : "injoignable"}</Status>
              </div>
              <div className="dash-row">
                <span>Voix</span>
                {system.voice ? (
                  <Status ok={system.voice.ok}>{system.voice.ok ? "en marche" : "injoignable"}</Status>
                ) : (
                  <span className="muted">désactivée</span>
                )}
              </div>
              <div className="dash-row">
                <span>File d'attente</span>
                <strong>
                  {system.queue.active} / {system.queue.slots} en cours · {system.queue.waiting} en attente
                </strong>
              </div>
              <div className="dash-row">
                <span>Documents</span>
                <strong>
                  {Object.entries(system.database.documents)
                    .map(([k, n]) => `${n} ${{ ready: "prêts", pending: "en attente", processing: "en cours", failed: "en échec" }[k] ?? k}`)
                    .join(" · ") || "aucun"}
                </strong>
              </div>
              <div className="dash-row">
                <span>Sauvegarde</span>
                {system.backup?.last_ok_at ? (
                  <Status
                    ok={
                      system.backup.last?.ok !== false &&
                      (!system.backup.max_age_hours ||
                        (system.backup.age_hours ?? 0) <= system.backup.max_age_hours)
                    }
                  >
                    il y a {fmt(system.backup.age_hours, 0)} h
                    {system.backup.size_bytes ? ` · ${fmt(system.backup.size_bytes / 1048576, 1)} Mo` : ""}
                  </Status>
                ) : (
                  <Status ok={false}>aucune</Status>
                )}
              </div>
            </>
          )}
        </Card>
      </div>

      <h2 className="dash-title">Questions, {PERIODS.find((p) => p.hours === hours)?.label}</h2>
      {t && (
        <div className="dash-stats">
          <Stat label="questions" value={nf.format(t.questions)} sub={`${t.users} utilisateur(s)`} />
          <Stat
            label="échecs"
            value={nf.format(t.failed)}
            sub={t.questions ? `${fmt((100 * t.failed) / t.questions, 1)} %` : undefined}
          />
          <Stat label="durée médiane" value={duration(t.p50_ms)} sub={`95 % sous ${duration(t.p95_ms)}`} />
          <Stat label="premier mot (médiane)" value={duration(t.first_token_p50_ms)} />
          <Stat
            label="tokens"
            value={nf.format(t.prompt_tokens + t.completion_tokens)}
            sub={`dont ${nf.format(t.completion_tokens)} écrits`}
          />
          <Stat label="annulées" value={nf.format(t.cancelled)} />
          <Stat label="tentatives signalées" value={nf.format(report.security.length)} sub={`${t.failed_logins} connexion(s) refusée(s)`} />
        </div>
      )}

      {report && (
        <div className="dash-grid-cards two">
          <Card title="Questions par période">
            <VolumeChart points={points} bucket={report.bucket} />
          </Card>
          <Card title="Durée des réponses réussies">
            <LatencyChart points={points} bucket={report.bucket} />
          </Card>
        </div>
      )}
      {report && (
        <button className="link" onClick={() => setShowTable(!showTable)}>
          {showTable ? "Masquer le tableau des périodes" : "Voir le tableau des périodes"}
        </button>
      )}
      {report && showTable && (
        <div className="dash-table-wrap">
          <table className="dash-table">
            <thead>
              <tr>
                <th>Période</th>
                <th>Réussies</th>
                <th>Échecs</th>
                <th>Annulées</th>
                <th>Signalées</th>
                <th>Médiane</th>
                <th>95 %</th>
              </tr>
            </thead>
            <tbody>
              {points
                .filter((p) => p.ok + p.failed + p.cancelled > 0)
                .map((p) => (
                  <tr key={p.ms}>
                    <td>{bucketLabel(p.ms, report.bucket, true)}</td>
                    <td>{p.ok}</td>
                    <td>{p.failed}</td>
                    <td>{p.cancelled}</td>
                    <td>{p.flagged}</td>
                    <td>{duration(p.p50_ms)}</td>
                    <td>{duration(p.p95_ms)}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      )}

      {report && (
        <div className="dash-grid-cards two">
          <Card title="Temps d'inférence par étape (questions réussies)">
            {steps.length === 0 && <p className="muted">Aucune question réussie sur la période.</p>}
            <div className="dash-table-wrap">
              <table className="dash-table dash-steps">
                <thead>
                  <tr>
                    <th>Étape</th>
                    <th className="num">Médiane</th>
                    <th className="num">95 %</th>
                    <th aria-hidden />
                  </tr>
                </thead>
                <tbody>
                  {steps.map((s) => (
                    <tr key={s.step} className={s.step === "total" ? "total" : undefined}>
                      <td>{STEP_LABEL[s.step]}</td>
                      <td className="num">{duration(s.p50_ms)}</td>
                      <td className="num">{duration(s.p95_ms)}</td>
                      <td className="bar">
                        <div>
                          <span className="p95" style={{ width: `${(100 * s.p95_ms) / maxStep}%` }} />
                          <span className="p50" style={{ width: `${(100 * s.p50_ms) / maxStep}%` }} />
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
          <Card title="Par mode et par utilisateur">
            <div className="dash-table-wrap">
              <table className="dash-table">
                <thead>
                  <tr>
                    <th>Mode</th>
                    <th className="num">Questions</th>
                    <th className="num">Échecs</th>
                    <th className="num">Médiane</th>
                  </tr>
                </thead>
                <tbody>
                  {report.modes.map((m) => (
                    <tr key={m.mode}>
                      <td>{MODE_LABEL[m.mode] ?? m.mode}</td>
                      <td className="num">{m.questions}</td>
                      <td className="num">{m.failed}</td>
                      <td className="num">{duration(m.p50_ms)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="dash-table-wrap">
              <table className="dash-table">
                <thead>
                  <tr>
                    <th>Identifiant</th>
                    <th className="num">Questions</th>
                    <th className="num">Échecs</th>
                    <th className="num">Signalées</th>
                    <th>Dernière</th>
                  </tr>
                </thead>
                <tbody>
                  {report.users.map((u) => (
                    <tr key={u.user_id ?? "?"} className={u.flagged ? "flagged" : undefined}>
                      <td>{u.username ?? "—"}</td>
                      <td className="num">{u.questions}</td>
                      <td className="num">{u.failed}</td>
                      <td className="num">{u.flagged}</td>
                      <td>{dateTime(u.last_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      )}

      {report && (
        <section className={report.security.length ? "dash-card wide dash-security" : "dash-card wide"}>
          <div className="dash-security-head">
            <div className="holo">
              <Hologramme carre fond={false} intro={false} alerte={flaggedRecently} />
            </div>
            <div>
              <h3>Tentatives interdites</h3>
              <p className="dash-sub">
                Injections de consignes, demandes de modification, requêtes refusées, actions
                réservées. Seul le motif reconnu est gardé, jamais la question entière.
              </p>
            </div>
          </div>
          {report.security.length === 0 ? (
            <p className="muted">Aucune sur la période.</p>
          ) : (
            <div className="dash-table-wrap">
              <table className="dash-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Identifiant</th>
                    <th>Type</th>
                    <th>Motif reconnu</th>
                    <th>Où</th>
                    <th>Adresse</th>
                  </tr>
                </thead>
                <tbody>
                  {report.security.map((e) => (
                    <tr key={e.id}>
                      <td>{dateTime(e.at)}</td>
                      <td>
                        <strong>{e.username ?? "—"}</strong>
                      </td>
                      <td>
                        <span className="dash-kind">{KIND_LABEL[e.kind] ?? e.reason}</span>
                      </td>
                      <td className="dash-match">{e.match ?? "—"}</td>
                      <td>{e.path ?? (e.conversation_id ? `conversation ${e.conversation_id}` : "—")}</td>
                      <td>{e.client ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {report && (
        <Card title="Dernières erreurs" wide>
          {report.errors.length === 0 ? (
            <p className="muted">Aucune sur la période.</p>
          ) : (
            <div className="dash-table-wrap">
              <table className="dash-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Identifiant</th>
                    <th>Issue</th>
                    <th>Mode</th>
                    <th>Durée</th>
                    <th>Erreur</th>
                  </tr>
                </thead>
                <tbody>
                  {report.errors.map((e, i) => (
                    <tr key={`${e.at}${i}`}>
                      <td>{dateTime(e.at)}</td>
                      <td>{e.username ?? "—"}</td>
                      <td>
                        {e.outcome === "queue_full" ? "file pleine" : "échec"} {e.status ?? ""}
                      </td>
                      <td>{e.mode ? (MODE_LABEL[e.mode] ?? e.mode) : "—"}</td>
                      <td>{duration(e.total_ms)}</td>
                      <td className="dash-match">{e.error ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}
    </section>
  );
}
