// Images d'Archivizai dans un résultat SQL : les cellules qui contiennent un chemin d'image
// (generated/….jpg) deviennent une galerie. Même règle que app.archivizai.is_image.

import type { SqlResult } from "./types";

const IMAGE = /^(generated|original)\/[A-Za-z0-9][A-Za-z0-9_.-]*\.(jpe?g|png|webp)$/i;

export interface ResultImage {
  path: string;
  url: string;
  caption: string; // les autres valeurs de la ligne
}

export function imagesOf(sql: SqlResult | null | undefined): ResultImage[] {
  if (sql?.source !== "archivizai") return [];
  const images: ResultImage[] = [];
  const seen = new Set<string>();
  for (const row of sql.rows ?? []) {
    const caption = row
      .filter((cell) => cell !== null && cell !== "" && !isImage(cell))
      .map((cell) => shortDate(String(cell)))
      .join(" · ");
    for (const cell of row) {
      if (!isImage(cell) || seen.has(cell)) continue;
      seen.add(cell);
      images.push({
        path: cell,
        url: `/admin/archivizai/image?path=${encodeURIComponent(cell)}`,
        caption,
      });
    }
  }
  return images;
}

function isImage(cell: unknown): cell is string {
  return typeof cell === "string" && IMAGE.test(cell);
}

/** « 2026-11-29T10:12:13+00:00 » → « 29/11/2026 » */
function shortDate(text: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})T\d{2}:\d{2}/.exec(text);
  return m ? `${m[3]}/${m[2]}/${m[1]}` : text;
}
