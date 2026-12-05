// Pièces communes des graphiques (supervision, réponses de la base métier) : graduations,
// largeur suivie, infobulle, légende. Couleurs et tracés : règles du skill dataviz.

import { useEffect, useRef, useState } from "react";

/** Couleurs des séries, dans l'ordre fixe de la palette validée (jamais recyclées). */
export const SERIES_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"];

export const nf = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 2 });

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

export function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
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

export interface Tip {
  x: number;
  y: number;
  title: string;
  rows: { color: string; label: string; value: string }[];
}

export function Tooltip({ tip }: { tip: Tip | null }) {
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

export function Legend({ items, line }: { items: { color: string; label: string }[]; line?: boolean }) {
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
