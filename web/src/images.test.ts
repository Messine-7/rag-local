import { expect, test } from "vitest";
import { imagesOf } from "./images";
import type { SqlResult } from "./types";

const result = (rows: unknown[][], source = "archivizai"): SqlResult => ({
  query: "SELECT …",
  source,
  columns: [],
  rows,
  truncated: false,
  tables: [],
  attempts: 1,
  error: null,
});

test("chemins d'images, sans doublon, légendés par le reste de la ligne", () => {
  const images = imagesOf(
    result([
      ["nancy", "generated/a_1.jpg", "2026-11-29T10:12:13+00:00"],
      ["steve", "generated/a_1.jpg", null],
      ["steve", "", "original/b.png"],
    ]),
  );
  expect(images.map((i) => i.path)).toEqual(["generated/a_1.jpg", "original/b.png"]);
  expect(images[0].caption).toBe("nancy · 29/11/2026");
  expect(images[0].url).toBe("/admin/archivizai/image?path=generated%2Fa_1.jpg");
});

test("rien hors d'archivizai, ni pour un autre chemin", () => {
  expect(imagesOf(result([["generated/a.jpg"]], "metier"))).toEqual([]);
  expect(imagesOf(result([["../a.jpg"], ["generated/../a.jpg"], ["https://x/a.jpg"], [3]]))).toEqual([]);
  expect(imagesOf(null)).toEqual([]);
});
