import { describe, expect, it } from "vitest";
import { scaleTicks, shares, smoothPath, tint } from "./SqlChart";

describe("scaleTicks", () => {
  it("part de zéro pour des valeurs positives", () => {
    expect(scaleTicks(3, 7)).toEqual([0, 2, 4, 6, 8]);
  });
  it("couvre les valeurs négatives", () => {
    expect(scaleTicks(-30, 70)).toEqual([-50, -25, 0, 25, 50, 75]);
  });
  it("garde une échelle pour des valeurs toutes nulles", () => {
    expect(scaleTicks(0, 0)).toEqual([0, 1]);
  });
});

describe("shares", () => {
  it("donne la part de chaque tranche en pourcentage", () => {
    expect(shares([1, 3, null])).toEqual([25, 75, 0]);
  });
});

describe("smoothPath", () => {
  it("passe par chaque point", () => {
    const d = smoothPath([[0, 10], [10, 0], [20, 5]]);
    expect(d.startsWith("M0.0,10.0")).toBe(true);
    expect(d).toContain(" 10.0,0.0C");
    expect(d.endsWith(" 20.0,5.0")).toBe(true);
  });
  it("trace des segments droits pour deux points", () => {
    expect(smoothPath([[0, 0], [10, 10]])).toBe("M0.0,0.0L10.0,10.0");
  });
  it("ne dépasse pas un palier (tangente nulle)", () => {
    const d = smoothPath([[0, 0], [10, 5], [20, 5], [30, 0]]);
    expect(d).toContain("C13.3,5.0 16.7,5.0 20.0,5.0");
  });
});

describe("tint", () => {
  it("éclaircit vers le blanc", () => {
    expect(tint("#000000", 0.5)).toBe("#808080");
    expect(tint("#257de0", 0)).toBe("#257de0");
  });
});
