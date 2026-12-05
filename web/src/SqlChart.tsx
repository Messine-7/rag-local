// Graphique d'une réponse de la base métier (camembert, courbe, barres), demandé dans la
// question. Les données viennent du serveur (app/charts.py), calculées à partir des lignes de
// la requête SQL : rien n'est inventé ici. Le tableau du résultat, sous « Requête SQL », sert
// de vue tableau.

import { useState } from "react";
import { Legend, nf, SERIES_COLORS, type Tip, Tooltip, useWidth } from "./chartKit";
import type { SqlChart as Chart } from "./types";

const OTHERS = "Autres";
const OTHERS_COLOR = "#9a9896"; // « Autres » : gris neutre, pas une couleur de série
const SURFACE = "#faf9f8"; // fond de la réponse : écart de 2 px entre les marques
const KIND_LABEL = { pie: "Camembert", line: "Courbe", bar: "Barres" } as const;

const value = (v: number | null | undefined) => (v == null ? "—" : nf.format(v));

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

/** Parts du camembert, en pourcentage arrondi (pour la légende et l'infobulle). */
export function shares(values: (number | null)[]): number[] {
  const total = values.reduce<number>((sum, v) => sum + (v ?? 0), 0);
  return values.map((v) => (total > 0 ? ((v ?? 0) / total) * 100 : 0));
}

const percent = (p: number) => `${p < 1 && p > 0 ? "< 1" : nf.format(Math.round(p))} %`;
const short = (text: string, max = 22) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);

export default function SqlChart({ chart }: { chart: Chart }) {
  if (chart.error) {
    return <p className="muted small">Graphique ({KIND_LABEL[chart.kind].toLowerCase()}) impossible : {chart.error}.</p>;
  }
  const series = chart.series ?? [];
  const labels = chart.labels ?? [];
  if (!series.length || !labels.length) return null;
  const title = `${series.map((s) => s.name).join(", ")} par ${chart.label}`;
  return (
    <figure className="sql-chart">
      <figcaption>
        {KIND_LABEL[chart.kind]} · {title}
      </figcaption>
      {chart.kind === "pie" && <Pie labels={labels} values={series[0].values} name={series[0].name} />}
      {chart.kind === "line" && <Lines labels={labels} series={series} title={title} />}
      {chart.kind === "bar" && <Bars labels={labels} series={series} title={title} />}
      {chart.note && <p className="muted small">{chart.note}</p>}
    </figure>
  );
}

type Series = { name: string; values: (number | null)[] };

function Pie({ labels, values, name }: { labels: string[]; values: (number | null)[]; name: string }) {
  const [active, setActive] = useState<number | null>(null);
  const pct = shares(values);
  const colors = labels.map((l, i) => (l === OTHERS && i === labels.length - 1 ? OTHERS_COLOR : SERIES_COLORS[i]));
  const r = 92;
  const c = r + 4;
  let angle = -Math.PI / 2; // première part à midi, dans le sens des aiguilles d'une montre
  const slices = pct.map((p, i) => {
    const a0 = angle;
    angle += (p / 100) * Math.PI * 2;
    const a1 = angle;
    const large = a1 - a0 > Math.PI ? 1 : 0;
    const pt = (a: number) => `${(c + r * Math.cos(a)).toFixed(2)},${(c + r * Math.sin(a)).toFixed(2)}`;
    const d =
      p >= 99.999
        ? `M${c},${c - r} A${r},${r} 0 1 1 ${c - 0.01},${c - r} Z`
        : `M${c},${c} L${pt(a0)} A${r},${r} 0 ${large} 1 ${pt(a1)} Z`;
    return { d, i };
  });

  return (
    <div className="sql-pie">
      <svg width={c * 2} height={c * 2} role="img" aria-label={`Camembert : ${name} par part`}>
        {slices.map(({ d, i }) => (
          <path
            key={i}
            d={d}
            fill={colors[i]}
            stroke={SURFACE}
            strokeWidth={2}
            strokeLinejoin="round"
            opacity={active === null || active === i ? 1 : 0.45}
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
      {/* Légende = étiquettes directes : nom, valeur et part de chaque tranche */}
      <ul className="sql-pie-legend">
        {labels.map((label, i) => (
          <li
            key={label + i}
            className={active === i ? "on" : undefined}
            onPointerEnter={() => setActive(i)}
            onPointerLeave={() => setActive(null)}
          >
            <span className="dash-legend-box" style={{ background: colors[i] }} aria-hidden />
            <span className="sql-pie-name">{label}</span>
            <strong>{percent(pct[i])}</strong>
            <span className="muted">{value(values[i])}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

const M = { top: 10, right: 16, bottom: 26, left: 52 };

function Lines({ labels, series, title }: { labels: string[]; series: Series[]; title: string }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const height = 220;
  const w = Math.max(10, width - M.left - M.right);
  const h = height - M.top - M.bottom;
  const all = series.flatMap((s) => s.values).filter((v): v is number => v != null);
  const ticks = scaleTicks(Math.min(...all), Math.max(...all));
  const lo = ticks[0];
  const hi = ticks[ticks.length - 1];
  const step = labels.length > 1 ? w / (labels.length - 1) : 0;
  const x = (i: number) => M.left + (labels.length > 1 ? step * i : w / 2);
  const y = (v: number) => M.top + h * (1 - (v - lo) / (hi - lo));
  const every = Math.ceil(labels.length / Math.max(1, Math.floor(w / 64)));
  const path = (values: (number | null)[]) => {
    let d = "";
    let open = false;
    values.forEach((v, i) => {
      if (v == null) {
        open = false;
        return;
      }
      d += `${open ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      open = true;
    });
    return d;
  };
  const tip: Tip | null =
    hover === null
      ? null
      : {
          x: x(hover),
          y: M.top + 10,
          title: labels[hover],
          rows: series.map((s, k) => ({ color: SERIES_COLORS[k], label: s.name, value: value(s.values[hover]) })),
        };

  return (
    <div className="dash-chart" ref={ref}>
      {series.length > 1 && <Legend items={series.map((s, k) => ({ color: SERIES_COLORS[k], label: s.name }))} line />}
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
        {ticks.map((t) => (
          <g key={t}>
            <line x1={M.left} x2={width - M.right} y1={y(t)} y2={y(t)} className={t === 0 ? "dash-baseline" : "dash-grid"} />
            <text x={M.left - 8} y={y(t)} className="dash-axis" textAnchor="end" dominantBaseline="middle">
              {nf.format(t)}
            </text>
          </g>
        ))}
        {hover !== null && <line x1={x(hover)} x2={x(hover)} y1={M.top} y2={M.top + h} className="dash-crosshair" />}
        {series.map((s, k) => (
          <path
            key={s.name}
            d={path(s.values)}
            fill="none"
            stroke={SERIES_COLORS[k]}
            strokeWidth={2}
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        ))}
        {series.map((s, k) =>
          s.values.map((v, i) => {
            const alone = v != null && s.values[i - 1] == null && s.values[i + 1] == null;
            return v != null && (alone || hover === i) ? (
              <circle key={`${k}-${i}`} cx={x(i)} cy={y(v)} r={4} fill={SERIES_COLORS[k]} stroke={SURFACE} strokeWidth={2} />
            ) : null;
          }),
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
      <Tooltip tip={tip} />
    </div>
  );
}

/** Barres horizontales (les noms de catégories se lisent sans rotation), groupées par série. */
function Bars({ labels, series, title }: { labels: string[]; series: Series[]; title: string }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [tip, setTip] = useState<Tip | null>(null);
  const labelW = Math.min(150, Math.max(70, width * 0.3));
  const left = labelW + 8;
  const right = 52; // place pour la valeur au bout de la barre
  const barH = series.length > 1 ? 10 : 16;
  const gap = 2; // écart de 2 px entre les barres d'un groupe
  const rowH = series.length * barH + (series.length - 1) * gap + 10;
  const top = 18;
  const height = top + rowH * labels.length + 4;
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
    rows: series.map((s, k) => ({ color: SERIES_COLORS[k], label: s.name, value: value(s.values[i]) })),
  });

  return (
    <div className="dash-chart" ref={ref}>
      {series.length > 1 && <Legend items={series.map((s, k) => ({ color: SERIES_COLORS[k], label: s.name }))} />}
      <svg width={width} height={height} role="img" aria-label={`Barres : ${title}`}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={x(t)} x2={x(t)} y1={top - 4} y2={height - 4} className={t === 0 ? "dash-baseline" : "dash-grid"} />
            <text x={x(t)} y={10} className="dash-axis" textAnchor="middle">
              {nf.format(t)}
            </text>
          </g>
        ))}
        {labels.map((label, i) => {
          const y0 = top + rowH * i + 5;
          return (
            <g
              key={i}
              className="dash-hit"
              tabIndex={0}
              onPointerMove={(e) => {
                const rect = ref.current!.getBoundingClientRect();
                setTip(rowTip(i, e.clientX - rect.left, e.clientY - rect.top));
              }}
              onFocus={() => setTip(rowTip(i, left + w / 2, y0 + rowH / 2))}
              onPointerLeave={() => setTip(null)}
              onBlur={() => setTip(null)}
            >
              <rect x={0} y={y0 - 5} width={width} height={rowH} fill="transparent" />
              <text x={labelW} y={y0 + (rowH - 10) / 2} className="sql-bar-label" textAnchor="end" dominantBaseline="middle">
                {short(label, Math.max(8, Math.floor(labelW / 7)))}
              </text>
              {series.map((s, k) => {
                const v = s.values[i];
                if (v == null) return null;
                const by = y0 + k * (barH + gap);
                const a = x(Math.min(0, v));
                const b = x(Math.max(0, v));
                const len = Math.max(1, b - a);
                const r = Math.min(4, len / 2, barH / 2);
                // Bout arrondi côté valeur, carré sur la ligne de zéro
                const d =
                  v >= 0
                    ? `M${a},${by} H${a + len - r} Q${a + len},${by} ${a + len},${by + r} V${by + barH - r} Q${a + len},${by + barH} ${a + len - r},${by + barH} H${a} Z`
                    : `M${b},${by} H${b - len + r} Q${b - len},${by} ${b - len},${by + r} V${by + barH - r} Q${b - len},${by + barH} ${b - len + r},${by + barH} H${b} Z`;
                return (
                  <g key={k}>
                    <path d={d} fill={SERIES_COLORS[k]} />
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
