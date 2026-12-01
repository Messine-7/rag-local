import { describe, expect, it } from "vitest";
import { normalize } from "./Sidebar";

describe("normalize", () => {
  it("ignore accents et majuscules pour la recherche", () => {
    expect(normalize("Résumé du Référentiel")).toBe("resume du referentiel");
  });
});
