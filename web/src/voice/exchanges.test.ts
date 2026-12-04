import { describe, expect, it } from "vitest";
import type { ChatMessage } from "../types";
import { exchangesOf, preview } from "../Voice";

const msg = (key: string, role: "user" | "assistant", content: string): ChatMessage => ({
  key,
  role,
  content,
});

describe("exchangesOf", () => {
  it("associe chaque question à sa réponse, même en cours", () => {
    const exchanges = exchangesOf([
      msg("q1", "user", "Le plus vendu ?"),
      msg("r1", "assistant", "Iron Maiden."),
      msg("q2", "user", "Et ensuite ?"),
    ]);
    expect(exchanges.map((x) => [x.key, x.question.content, x.answer?.content])).toEqual([
      ["q1", "Le plus vendu ?", "Iron Maiden."],
      ["q2", "Et ensuite ?", undefined],
    ]);
  });
});

describe("preview", () => {
  it("retire renvois et Markdown", () => {
    expect(preview("Le **ROI** est de 12 % [1, 2].\n\n| a | b |")).toBe("Le ROI est de 12 %. a b");
  });
});
