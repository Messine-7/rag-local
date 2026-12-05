// Graphique d'une réponse de la base métier (camembert, courbe, barres), demandé dans la
// question. Les données viennent du serveur (app/charts.py), calculées à partir des lignes de
// la requête SQL : rien n'est inventé ici. Le tableau du résultat, sous « Requête SQL », sert
// de vue tableau.
//
// Style : carte blanche en relief, dégradés bleu → cyan, anneau épais pour le camembert,
// courbe lissée sur une aire en dégradé, colonnes arrondies, étiquettes en pastilles sur la
// plus grande valeur. Palette validée (scripts/validate_palette.js du skill dataviz, sur
// blanc) : bleu, cyan, violet, rose, jaune, vert, dans cet ordre, jamais recyclés.

import { type ReactNode, useId, useState } from "react";
import { nf, type Tip, Tooltip, useWidth } from "./chartKit";
import type { SqlChart as Chart } from "./types";

export const PALETTE = ["#257de0", "#13b5c8", "#7b5ce6", "#ec5a8a", "#f2a600", "#008a17"];
const OTHERS = "Autres";
const OTHERS_COLOR = "#a9a7a5"; // « Autres » : gris neutre, pas une couleur de série
const SURFACE = "#ffffff"; // fond de la carte : écart de 2 px entre les marques
const KIND_LABEL = { pie: "Camembert", line: "Courbe", bar: "Barres" } as const;

const value = (v: number | null | undefined) => (v == null ? "—" : nf.format(v));
const compact = new Intl.NumberFormat("fr-FR", { notation: "compact", maximumFractionDigits: 1 });
const tick = (v: number) => (Math.abs(v) >= 10000 ? compact.format(v) : nf.format(v));

/** Couleur éclaircie (mélange avec le blanc), pour le haut des dégradés. */
export function tint(hex: string, amount: number): string {
  const n = parseInt(hex.slice(1), 16);
  const mix = (c: number) => Math.round(c + (255 - c) * amount);
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map(mix);
  return `#${((r << 16) | (g << 8) | b).toString(16).padStart(6, "0")}`;
}

/** Graduations « rondes » couvrant lo..hi (0 inclus). */
export function scaleTicks(lo: number, hi: number, count = 4): number[] {
  const min = Math.min(0, lo);
  const max = Math.max(0, hi);
  if (max - min <= 0) return [0, 1];
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const ticks: number[] = [];
  for (let v = Math.floor(min / step) * step; v < max + step * 0.999; v += step) {
    ticks.push(Math.round(v * 1e6) / 1e6);
  }
  return ticks;
}

/** Parts du camembert, en pourcentage (pour la légende et le centre de l'anneau). */
export function shares(values: (number | null)[]): number[] {
  const total = values.reduce<number>((sum, v) => sum + (v ?? 0), 0);
  return values.map((v) => (total > 0 ? ((v ?? 0) / total) * 100 : 0));
}

/** Courbe lissée qui ne dépasse jamais les points (cubique monotone, Fritsch-Carlson). */
export function smoothPath(points: [number, number][]): string {
  const n = points.length;
  if (n === 0) return "";
  const f = (v: number) => v.toFixed(1);
  if (n < 3) return points.map(([x, y], i) => `${i ? "L" : "M"}${f(x)},${f(y)}`).join("");
  const dx = points.slice(1).map(([x], i) => x - points[i][0]);
  const m = points.slice(1).map(([, y], i) => (y - points[i][1]) / (dx[i] || 1));
  const t = points.map((_, i) =>
    i === 0 ? m[0] : i === n - 1 ? m[n - 2] : m[i - 1] * m[i] <= 0 ? 0 : (m[i - 1] + m[i]) / 2,
  );
  for (let i = 0; i < n - 1; i++) {
    if (m[i] === 0) {
      t[i] = 0;
      t[i + 1] = 0;
      continue;
    }
    const a = t[i] / m[i];
    const b = t[i + 1] / m[i];
    const s = a * a + b * b;
    if (s > 9) {
      const k = 3 / Math.sqrt(s);
      t[i] = k * a * m[i];
      t[i + 1] = k * b * m[i];
    }
  }
  let d = `M${f(points[0][0])},${f(points[0][1])}`;
  for (let i = 0; i < n - 1; i++) {
    const [x0, y0] = points[i];
    const [x1, y1] = points[i + 1];
    const h = dx[i] / 3;
    d += `C${f(x0 + h)},${f(y0 + t[i] * h)} ${f(x1 - h)},${f(y1 - t[i + 1] * h)} ${f(x1)},${f(y1)}`;
  }
  return d;
}

const percent = (p: number) => `${p < 1 && p > 0 ? "< 1" : nf.format(Math.round(p))} %`;
const short = (text: string, max = 22) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);

export default function SqlChart({ chart }: { chart: Chart }) {
  if (chart.error) {
    return (
      <p className="muted small">
        Graphique ({KIND_LABEL[chart.kind].toLowerCase()}) impossible : {chart.error}.
      </p>
    );
  }
  const series = chart.series ?? [];
  const labels = chart.labels ?? [];
  if (!series.length || !labels.length) return null;
  const title = `${series.map((s) => s.name).join(", ")} par ${chart.label}`;
  return (
    <figure className="sql-chart">
      <figcaption>
        <span className="sql-chart-kind">{KIND_LABEL[chart.kind]}</span>
        <strong>{title.charAt(0).toUpperCase() + title.slice(1).replace(/_/g, " ")}</strong>
      </figcaption>
      {chart.kind === "pie" && <Donut labels={labels} values={series[0].values} name={series[0].name} />}
      {chart.kind === "line" && <Area labels={labels} series={series} title={title} />}
      {chart.kind === "bar" &&
        (labels.length <= 12 && Math.max(...labels.map((l) => l.length)) <= 12 ? (
          <Columns labels={labels} series={series} title={title} />
        ) : (
          <Bars labels={labels} series={series} title={title} />
        ))}
      {chart.note && <p className="muted small sql-chart-note">{chart.note}</p>}
    </figure>
  );
}

type Series = { name: string; values: (number | null)[] };

/** Dégradés d'une série : du haut (clair) au bas (couleur pleine) ou de gauche à droite. */
function Gradients({ id, colors, horizontal }: { id: string; colors: string[]; horizontal?: boolean }) {
  return (
    <defs>
      {colors.map((c, k) => (
        <linearGradient key={k} id={`${id}-${k}`} x1="0" y1="0" x2={horizontal ? "1" : "0"} y2={horizontal ? "0" : "1"}>
          <stop offset="0" stopColor={horizontal ? tint(c, 0.35) : c} />
          <stop offset="1" stopColor={horizontal ? c : tint(c, 0.35)} />
        </linearGradient>
      ))}
    </defs>
  );
}

function Legend({ items, line }: { items: { color: string; label: string }[]; line?: boolean }) {
  return (
    <div className="sql-legend">
      {items.map((i) => (
        <span key={i.label}>
          <span className={line ? "sql-key-line" : "sql-key"} style={{ background: i.color }} aria-hidden />
          {i.label}
        </span>
      ))}
    </div>
  );
}

/** Pastille au-dessus d'une valeur (la plus grande), reliée par un trait fin. */
function Pin({ x, y, children }: { x: number; y: number; children: ReactNode }) {
  return (
    <div className="sql-pin" style={{ left: x, top: y }}>
      {children}
    </div>
  );
}

// --- Camembert : anneau épais -------------------------------------------------------------

function Donut({ labels, values, name }: { labels: string[]; values: (number | null)[]; name: string }) {
  const id = useId().replace(/:/g, "");
  const [active, setActive] = useState<number | null>(null);
  const pct = shares(values);
  const colors = labels.map((l, i) => (l === OTHERS && i === labels.length - 1 ? OTHERS_COLOR : PALETTE[i]));
  const R = 100;
  const r = 62;
  const pad = 8; // place pour la part qui s'avance au survol
  const c = R + pad;
  const point = (rad: number, a: number) => `${(c + rad * Math.cos(a)).toFixed(2)},${(c + rad * Math.sin(a)).toFixed(2)}`;
  let angle = -Math.PI / 2; // première part à midi, dans le sens des aiguilles d'une montre
  const slices = pct.map((p, i) => {
    const a0 = angle;
    angle += (p / 100) * Math.PI * 2;
    const a1 = angle;
    const large = a1 - a0 > Math.PI ? 1 : 0;
    const d =
      p >= 99.999
        ? `M${c},${c - R} A${R},${R} 0 1 1 ${c - 0.01},${c - R} Z M${c},${c - r} A${r},${r} 0 1 0 ${c + 0.01},${c - r} Z`
        : `M${point(R, a0)} A${R},${R} 0 ${large} 1 ${point(R, a1)} L${point(r, a1)} A${r},${r} 0 ${large} 0 ${point(r, a0)} Z`;
    const mid = (a0 + a1) / 2;
    return { d, i, dx: Math.cos(mid) * 6, dy: Math.sin(mid) * 6 };
  });
  const shown = active ?? 0; // au centre : la part survolée, sinon la plus grande

  return (
    <div className="sql-donut">
      <div className="sql-donut-ring">
        <svg width={c * 2} height={c * 2} role="img" aria-label={`Camembert : ${name} par part`}>
          <defs>
            {colors.map((col, i) => (
              <linearGradient key={i} id={`${id}-${i}`} x1="0" y1="0" x2="1" y2="1">
                <stop offset="0" stopColor={tint(col, 0.3)} />
                <stop offset="1" stopColor={col} />
              </linearGradient>
            ))}
          </defs>
          <circle cx={c} cy={c} r={(R + r) / 2} fill="none" stroke="#f1f0ef" strokeWidth={R - r} />
          {slices.map(({ d, i, dx, dy }) => (
            <path
              key={i}
              d={d}
              fill={`url(#${id}-${i})`}
              stroke={SURFACE}
              strokeWidth={2}
              strokeLinejoin="round"
              fillRule="evenodd"
              className="sql-slice"
              style={{ transform: active === i ? `translate(${dx}px, ${dy}px)` : undefined }}
              opacity={active === null || active === i ? 1 : 0.55}
              tabIndex={0}
              onPointerEnter={() => setActive(i)}
              onPointerLeave={() => setActive(null)}
              onFocus={() => setActive(i)}
              onBlur={() => setActive(null)}
            >
              <title>{`${labels[i]} : ${value(values[i])} (${percent(pct[i])})`}</title>
            </path>
          ))}
        </svg>
        <div className="sql-donut-center" aria-hidden>
          <strong>{percent(pct[shown])}</strong>
          <span>{short(labels[shown], 16)}</span>
        </div>
      </div>
      {/* Légende = étiquettes directes : nom, part et valeur de chaque tranche */}
      <ul className="sql-donut-legend">
        {labels.map((label, i) => (
          <li
            key={label + i}
            className={active === i ? "on" : undefined}
            onPointerEnter={() => setActive(i)}
            onPointerLeave={() => setActive(null)}
          >
            <span className="sql-key" style={{ background: colors[i] }} aria-hidden />
            <span className="sql-donut-name">{label}</span>
            <strong>{percent(pct[i])}</strong>
            <span className="muted">{value(values[i])}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// --- Courbe : aire en dégradé sous une courbe lissée --------------------------------------

const M = { top: 34, right: 18, bottom: 28, left: 48 };

function Area({ labels, series, title }: { labels: string[]; series: Series[]; title: string }) {
  const id = useId().replace(/:/g, "");
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const height = 250;
  const w = Math.max(10, width - M.left - M.right);
  const h = height - M.top - M.bottom;
  const all = series.flatMap((s) => s.values).filter((v): v is number => v != null);
  const ticks = scaleTicks(Math.min(...all), Math.max(...all));
  const lo = ticks[0];
  const hi = ticks[ticks.length - 1];
  const step = labels.length > 1 ? w / (labels.length - 1) : 0;
  const x = (i: number) => M.left + (labels.length > 1 ? step * i : w / 2);
  const y = (v: number) => M.top + h * (1 - (v - lo) / (hi - lo));
  const base = y(Math.max(lo, 0));
  const every = Math.ceil(labels.length / Math.max(1, Math.floor(w / 64)));
  // Morceaux sans valeur manquante : la courbe s'interrompt sur un trou
  const segments = (values: (number | null)[]) => {
    const out: [number, number][][] = [];
    let cur: [number, number][] = [];
    values.forEach((v, i) => {
      if (v == null) {
        if (cur.length) out.push(cur);
        cur = [];
      } else cur.push([x(i), y(v)]);
    });
    if (cur.length) out.push(cur);
    return out;
  };
  // Pastille sur le point le plus haut de la première série
  const first = series[0].values;
  const top = first.reduce<number>((best, v, i) => (v != null && (first[best] == null || v > (first[best] as number)) ? i : best), 0);
  const tip: Tip | null =
    hover === null
      ? null
      : {
          x: x(hover),
          y: M.top + 20,
          title: labels[hover],
          rows: series.map((s, k) => ({ color: PALETTE[k], label: s.name, value: value(s.values[hover]) })),
        };

  return (
    <div className="dash-chart sql-plot" ref={ref}>
      {series.length > 1 && <Legend items={series.map((s, k) => ({ color: PALETTE[k], label: s.name }))} line />}
      <svg
        width={width}
        height={height}
        role="img"
        aria-label={`Courbe : ${title}`}
        onPointerMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          const i = labels.length > 1 ? Math.round((e.clientX - rect.left - M.left) / step) : 0;
          setHover(i >= 0 && i < labels.length ? i : null);
        }}
        onPointerLeave={() => setHover(null)}
      >
        <defs>
          {series.map((_, k) => (
            <linearGradient key={k} id={`${id}-a${k}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor={PALETTE[k]} stopOpacity={series.length > 1 ? 0.22 : 0.32} />
              <stop offset="1" stopColor={PALETTE[k]} stopOpacity={0} />
            </linearGradient>
          ))}
        </defs>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={M.left} x2={width - M.right} y1={y(t)} y2={y(t)} className={t === 0 ? "dash-baseline" : "sql-grid"} />
            <text x={M.left - 10} y={y(t)} className="dash-axis" textAnchor="end" dominantBaseline="middle">
              {tick(t)}
            </text>
          </g>
        ))}
        {series.map((s, k) =>
          segments(s.values).map((pts, j) => (
            <path
              key={`a${k}-${j}`}
              d={`${smoothPath(pts)}L${pts[pts.length - 1][0].toFixed(1)},${base}L${pts[0][0].toFixed(1)},${base}Z`}
              fill={`url(#${id}-a${k})`}
            />
          )),
        )}
        {hover !== null && <line x1={x(hover)} x2={x(hover)} y1={M.top - 6} y2={M.top + h} className="dash-crosshair" />}
        {series.map((s, k) =>
          segments(s.values).map((pts, j) =>
            pts.length > 1 ? (
              <path
                key={`l${k}-${j}`}
                d={smoothPath(pts)}
                fill="none"
                stroke={PALETTE[k]}
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            ) : (
              <circle key={`l${k}-${j}`} cx={pts[0][0]} cy={pts[0][1]} r={4} fill={PALETTE[k]} />
            ),
          ),
        )}
        {first[top] != null && (
          <line x1={x(top)} x2={x(top)} y1={M.top - 8} y2={y(first[top] as number)} className="sql-pin-line" />
        )}
        {series.map((s, k) =>
          s.values.map((v, i) =>
            v != null && (hover === i || (k === 0 && i === top)) ? (
              <circle key={`${k}-${i}`} cx={x(i)} cy={y(v)} r={5} fill={SURFACE} stroke={PALETTE[k]} strokeWidth={2.5} />
            ) : null,
          ),
        )}
        {labels.map((label, i) =>
          i % every === 0 ? (
            <text
              key={i}
              x={x(i)}
              y={height - 8}
              className="dash-axis"
              textAnchor={labels.length > 1 && i === 0 ? "start" : i === labels.length - 1 && i > 0 ? "end" : "middle"}
            >
              {short(label, 12)}
            </text>
          ) : null,
        )}
      </svg>
      {first[top] != null && hover === null && (
        <Pin x={x(top)} y={M.top - 8}>
          {value(first[top])}
        </Pin>
      )}
      <Tooltip tip={tip} />
    </div>
  );
}

// --- Barres : colonnes arrondies (peu de catégories courtes), sinon barres horizontales ------

function Columns({ labels, series, title }: { labels: string[]; series: Series[]; title: string }) {
  const id = useId().replace(/:/g, "");
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const height = 250;
  const w = Math.max(10, width - M.left - M.right);
  const h = height - M.top - M.bottom;
  const all = series.flatMap((s) => s.values).filter((v): v is number => v != null);
  const ticks = scaleTicks(Math.min(...all), Math.max(...all));
  const lo = ticks[0];
  const hi = ticks[ticks.length - 1];
  const y = (v: number) => M.top + h * (1 - (v - lo) / (hi - lo));
  const band = w / labels.length;
  const gap = 2;
  const colW = Math.max(4, Math.min(34, (band * 0.62 - gap * (series.length - 1)) / series.length));
  const groupW = colW * series.length + gap * (series.length - 1);
  const first = series[0].values;
  const top = first.reduce<number>((best, v, i) => (v != null && (first[best] == null || v > (first[best] as number)) ? i : best), 0);
  const tip: Tip | null =
    hover === null
      ? null
      : {
          x: M.left + band * hover + band / 2,
          y: M.top + 20,
          title: labels[hover],
          rows: series.map((s, k) => ({ color: PALETTE[k], label: s.name, value: value(s.values[hover]) })),
        };

  return (
    <div className="dash-chart sql-plot" ref={ref}>
      {series.length > 1 && <Legend items={series.map((s, k) => ({ color: PALETTE[k], label: s.name }))} />}
      <svg width={width} height={height} role="img" aria-label={`Barres : ${title}`} onPointerLeave={() => setHover(null)}>
        <Gradients id={id} colors={series.map((_, k) => PALETTE[k])} />
        {ticks.map((t) => (
          <g key={t}>
            <line x1={M.left} x2={width - M.right} y1={y(t)} y2={y(t)} className={t === 0 ? "dash-baseline" : "sql-grid"} />
            <text x={M.left - 10} y={y(t)} className="dash-axis" textAnchor="end" dominantBaseline="middle">
              {tick(t)}
            </text>
          </g>
        ))}
        {labels.map((label, i) => {
          const x0 = M.left + band * i + (band - groupW) / 2;
          return (
            <g
              key={i}
              tabIndex={0}
              className="sql-hit"
              onPointerEnter={() => setHover(i)}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
              opacity={hover === null || hover === i ? 1 : 0.45}
            >
              <rect x={M.left + band * i} y={M.top} width={band} height={h} fill="transparent" />
              {series.map((s, k) => {
                const v = s.values[i];
                if (v == null) return null;
                const bx = x0 + k * (colW + gap);
                const a = y(Math.max(0, v));
                const b = y(Math.min(0, v));
                const len = Math.max(1, b - a);
                const r = Math.min(6, len / 2, colW / 2);
                // Bout arrondi côté valeur, carré sur la ligne de zéro
                const d =
                  v >= 0
                    ? `M${bx},${b} V${a + r} Q${bx},${a} ${bx + r},${a} H${bx + colW - r} Q${bx + colW},${a} ${bx + colW},${a + r} V${b} Z`
                    : `M${bx},${a} V${b - r} Q${bx},${b} ${bx + r},${b} H${bx + colW - r} Q${bx + colW},${b} ${bx + colW},${b - r} V${a} Z`;
                return <path key={k} d={d} fill={`url(#${id}-${k})`} />;
              })}
              <text x={M.left + band * i + band / 2} y={height - 8} className="dash-axis" textAnchor="middle">
                {short(label, Math.max(4, Math.floor(band / 7)))}
              </text>
            </g>
          );
        })}
      </svg>
      {first[top] != null && hover === null && (
        <Pin x={M.left + band * top + (band - groupW) / 2 + colW / 2} y={y(Math.max(0, first[top] as number)) - 6}>
          {value(first[top])}
        </Pin>
      )}
      <Tooltip tip={tip} />
    </div>
  );
}

/** Barres horizontales (noms longs ou nombreux : lisibles sans rotation), groupées par série. */
function Bars({ labels, series, title }: { labels: string[]; series: Series[]; title: string }) {
  const id = useId().replace(/:/g, "");
  const [ref, width] = useWidth<HTMLDivElement>();
  const [tip, setTip] = useState<Tip | null>(null);
  const labelW = Math.min(150, Math.max(70, width * 0.3));
  const left = labelW + 10;
  const right = 56; // place pour la valeur au bout de la barre
  const barH = series.length > 1 ? 10 : 14;
  const gap = 2; // écart de 2 px entre les barres d'un groupe
  const rowH = series.length * barH + (series.length - 1) * gap + 12;
  const topY = 20;
  const height = topY + rowH * labels.length + 4;
  const w = Math.max(10, width - left - right);
  const all = series.flatMap((s) => s.values).filter((v): v is number => v != null);
  const ticks = scaleTicks(Math.min(...all), Math.max(...all), Math.max(3, Math.min(5, Math.floor(w / 70))));
  const lo = ticks[0];
  const hi = ticks[ticks.length - 1];
  const x = (v: number) => left + (w * (v - lo)) / (hi - lo);
  const rowTip = (i: number, px: number, py: number): Tip => ({
    x: px,
    y: py,
    title: labels[i],
    rows: series.map((s, k) => ({ color: PALETTE[k], label: s.name, value: value(s.values[i]) })),
  });

  return (
    <div className="dash-chart sql-plot" ref={ref}>
      {series.length > 1 && <Legend items={series.map((s, k) => ({ color: PALETTE[k], label: s.name }))} />}
      <svg width={width} height={height} role="img" aria-label={`Barres : ${title}`}>
        <Gradients id={id} colors={series.map((_, k) => PALETTE[k])} horizontal />
        {ticks.map((t) => (
          <g key={t}>
            <line x1={x(t)} x2={x(t)} y1={topY - 4} y2={height - 4} className={t === 0 ? "dash-baseline" : "sql-grid"} />
            <text x={x(t)} y={10} className="dash-axis" textAnchor="middle">
              {tick(t)}
            </text>
          </g>
        ))}
        {labels.map((label, i) => {
          const y0 = topY + rowH * i + 6;
          return (
            <g
              key={i}
              className="sql-hit"
              tabIndex={0}
              onPointerMove={(e) => {
                const rect = ref.current!.getBoundingClientRect();
                setTip(rowTip(i, e.clientX - rect.left, e.clientY - rect.top));
              }}
              onFocus={() => setTip(rowTip(i, left + w / 2, y0 + rowH / 2))}
              onPointerLeave={() => setTip(null)}
              onBlur={() => setTip(null)}
            >
              <rect x={0} y={y0 - 6} width={width} height={rowH} fill="transparent" />
              <text x={labelW} y={y0 + (rowH - 12) / 2} className="sql-bar-label" textAnchor="end" dominantBaseline="middle">
                {short(label, Math.max(8, Math.floor(labelW / 7)))}
              </text>
              {series.map((s, k) => {
                const v = s.values[i];
                if (v == null) return null;
                const by = y0 + k * (barH + gap);
                const a = x(Math.min(0, v));
                const b = x(Math.max(0, v));
                const len = Math.max(1, b - a);
                const r = Math.min(barH / 2, len / 2);
                const d =
                  v >= 0
                    ? `M${a},${by} H${a + len - r} Q${a + len},${by} ${a + len},${by + r} V${by + barH - r} Q${a + len},${by + barH} ${a + len - r},${by + barH} H${a} Z`
                    : `M${b},${by} H${b - len + r} Q${b - len},${by} ${b - len},${by + r} V${by + barH - r} Q${b - len},${by + barH} ${b - len + r},${by + barH} H${b} Z`;
                return (
                  <g key={k}>
                    <path d={d} fill={`url(#${id}-${k})`} />
                    {series.length === 1 && (
                      <text
                        x={v >= 0 ? b + 6 : a - 6}
                        y={by + barH / 2}
                        className="dash-axis"
                        textAnchor={v >= 0 ? "start" : "end"}
                        dominantBaseline="middle"
                      >
                        {nf.format(v)}
                      </text>
                    )}
                  </g>
                );
              })}
            </g>
          );
        })}
      </svg>
      <Tooltip tip={tip} />
    </div>
  );
}
