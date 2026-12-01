import { describe, expect, it } from "vitest";
import { SseParser } from "./sse";

describe("SseParser", () => {
  it("découpe les évènements, même coupés au milieu", () => {
    const parser = new SseParser();
    expect(parser.feed('event: meta\ndata: {"a"')).toEqual([]);
    expect(parser.feed(': 1}\n\nevent: token\ndata: {"text": "Bon"}\n\n')).toEqual([
      { event: "meta", data: '{"a": 1}' },
      { event: "token", data: '{"text": "Bon"}' },
    ]);
  });

  it("accepte les fins de ligne CRLF et ignore les commentaires", () => {
    const parser = new SseParser();
    expect(parser.feed(": ping\r\n\r\nevent: done\r\ndata: {}\r\n\r\n")).toEqual([
      { event: "done", data: "{}" },
    ]);
  });

  it("joint plusieurs lignes data et rend le dernier évènement au flush", () => {
    const parser = new SseParser();
    expect(parser.feed("data: a\ndata: b")).toEqual([]);
    expect(parser.flush()).toEqual([{ event: "message", data: "a\nb" }]);
  });
});
