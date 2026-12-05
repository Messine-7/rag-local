import { describe, expect, it } from "vitest";
import { speechThreshold } from "./recorder";

describe("speechThreshold", () => {
  it("garde le seuil minimal dans une pièce calme", () => {
    expect(speechThreshold(0)).toBe(0.06);
    expect(speechThreshold(0.01)).toBe(0.06);
  });

  it("monte avec le bruit de fond, pour que le silence après la parole soit reconnu", () => {
    expect(speechThreshold(0.08)).toBeCloseTo(0.2);
  });

  it("reste plafonné si l'on parlait déjà pendant la mesure du bruit", () => {
    expect(speechThreshold(0.5)).toBe(0.3);
  });
});
