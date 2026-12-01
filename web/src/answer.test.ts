import { describe, expect, it } from "vitest";
import { linkCitations } from "./Answer";

describe("linkCitations", () => {
  it("transforme les renvois en liens vers les sources", () => {
    expect(linkCitations("Vrai [1] et [2, 3].")).toBe(
      "Vrai [1](#cite-1) et [2](#cite-2)[3](#cite-3).",
    );
  });

  it("ne touche ni aux liens Markdown ni au texte entre crochets", () => {
    expect(linkCitations("[voir](http://x) [note]")).toBe("[voir](http://x) [note]");
  });
});
