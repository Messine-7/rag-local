import { describe, expect, it } from "vitest";
import { scaleTicks, shares } from "./SqlChart";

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
