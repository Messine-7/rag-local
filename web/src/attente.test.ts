import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import Answer from "./Answer";
import type { ChatMessage } from "./types";

// Tests sous Node : l'hologramme interroge window.matchMedia dès le premier rendu
beforeAll(() => void vi.stubGlobal("window", {}));
afterAll(() => void vi.unstubAllGlobals());

const render = (message: Partial<ChatMessage>, chat?: boolean) =>
  renderToStaticMarkup(
    createElement(Answer, {
      message: { key: "a", role: "assistant", content: "", pending: true, ...message },
      chat,
    }),
  );

describe("attente de la réponse", () => {
  it("dans le chat : hologramme seul, libellé réservé aux lecteurs d'écran", () => {
    const html = render({}, true);
    expect(html).toContain('class="answer attente"');
    expect(html).toContain('<p class="sr-only">Recherche en cours…</p>');
  });

  it("dans le chat : la position en file d'attente reste affichée", () => {
    expect(render({ queue: { position: 2, wait_s: 30 } }, true)).toContain('<p class="queue">');
  });

  it("dans le chat : plus de mise en page d'attente dès le premier mot", () => {
    expect(render({ content: "Bonjour" }, true)).not.toContain("attente");
  });

  it("dans les cadres du mode vocal : rendu inchangé", () => {
    const html = render({});
    expect(html).toContain('class="answer"');
    expect(html).toContain('<p class="muted thinking">Recherche en cours…</p>');
  });
});
