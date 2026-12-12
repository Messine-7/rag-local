import { describe, expect, it } from "vitest";
import { niceTicks } from "./chartKit";
import { fillSeries, percent, reportRate } from "./Dashboard";
import type { QuestionsReport } from "./types";

const report = (series: QuestionsReport["series"], since: string) =>
  ({ bucket: "hour", since, series }) as unknown as QuestionsReport;

describe("fillSeries", () => {
  it("garde chaque période de la fenêtre, vides comprises", () => {
    const since = "2026-12-05T08:30:00+00:00";
    const now = Date.parse("2026-12-05T11:10:00Z");
    const points = fillSeries(
      report(
        [
          { t: "2026-12-05T09:00:00+00:00", ok: 3, failed: 1, cancelled: 0, flagged: 1, p50_ms: 2000, p95_ms: 4000 },
        ],
        since,
      ),
      now,
    );
    expect(points.map((p) => new Date(p.ms).toISOString().slice(11, 13))).toEqual(["08", "09", "10", "11"]);
    expect(points[1].ok).toBe(3);
    expect(points[0]).toMatchObject({ ok: 0, failed: 0, p50_ms: null });
  });
});

describe("niceTicks", () => {
  it("graduations rondes qui couvrent le maximum", () => {
    expect(niceTicks(7)).toEqual([0, 2, 4, 6, 8]);
    expect(niceTicks(1)).toEqual([0, 0.25, 0.5, 0.75, 1]);
    expect(niceTicks(0)).toEqual([0, 1]);
  });
});

describe("qualité des réponses", () => {
  it("parts en pourcentage, non mesuré en tiret", () => {
    expect(percent(0.9)).toBe("90 %");
    expect(percent(null)).toBe("—");
  });
  it("part des réponses signalées, rien sans réponse", () => {
    expect(reportRate(1, 40)).toBe("2,5 % des réponses");
    expect(reportRate(0, 0)).toBeUndefined();
  });
});
