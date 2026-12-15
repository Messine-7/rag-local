import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import Answer from "./Answer";
import type { ChatMessage } from "./types";

// Tests sous Node : l'hologramme interroge window.matchMedia dès le premier rendu
beforeAll(() => void vi.stubGlobal("window", {}));
afterAll(() => void vi.unstubAllGlobals());

const render = (message: Partial<ChatMessage>) =>
  renderToStaticMarkup(
    createElement(Answer, {
      message: { key: "a", role: "assistant", content: "", pending: true, ...message },
    }),
  );

// Même rendu dans le chat écrit et dans les cadres du mode vocal
describe("attente de la réponse", () => {
  it("hologramme seul, libellé réservé aux lecteurs d'écran", () => {
    const html = render({});
    expect(html).toContain('class="answer attente"');
    expect(html).toContain('<p class="sr-only">Recherche en cours…</p>');
  });

  it("la position en file d'attente reste affichée", () => {
    expect(render({ queue: { position: 2, wait_s: 30 } })).toContain('<p class="queue">');
  });

  it("plus de mise en page d'attente dès le premier mot", () => {
    expect(render({ content: "Bonjour" })).not.toContain("attente");
  });
});
