import { describe, expect, it } from "vitest";
import { takeSentences } from "./sentences";

describe("takeSentences", () => {
  it("garde une phrase inachevée pour la suite", () => {
    expect(takeSentences("Iron Maiden est l'artiste qui a vendu")).toEqual({
      sentences: [],
      rest: "Iron Maiden est l'artiste qui a vendu",
    });
  });

  it("rend les phrases complètes, et regroupe les plus courtes", () => {
    const text =
      "Oui. Iron Maiden est l'artiste qui a vendu le plus de pistes, 140 au total. U2 suit";
    expect(takeSentences(text)).toEqual({
      sentences: ["Oui. Iron Maiden est l'artiste qui a vendu le plus de pistes, 140 au total."],
      rest: "U2 suit",
    });
  });

  it("ne coupe pas un nombre décimal", () => {
    const { sentences } = takeSentences(
      "Le chiffre d'affaires moyen par facture est de 5.65 dollars sur toute la période. Fin",
    );
    expect(sentences).toEqual([
      "Le chiffre d'affaires moyen par facture est de 5.65 dollars sur toute la période.",
    ]);
  });

  it("à la fin, rend tout ce qui reste", () => {
    expect(takeSentences("Merci", true)).toEqual({ sentences: ["Merci"], rest: "" });
    expect(takeSentences("  ", true)).toEqual({ sentences: [], rest: "" });
  });
});
