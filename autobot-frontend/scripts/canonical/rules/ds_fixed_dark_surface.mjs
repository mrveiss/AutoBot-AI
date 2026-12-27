// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFile } from "node:fs/promises";

import { makeDiagnostic } from "../diagnostic.mjs";
import { relPath } from "../kit.mjs";

export const RULE_ID = "ds-fixed-dark-surface";
export const ISSUE = "#24014";
export const SEVERITY = "block";
export const TARGETS = ["autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui/src"];
export const EXTENSIONS = [".vue", ".ts", ".css"];
export const DESCRIPTION =
  "a background in a fixed slate colour -- it stays dark in the light themes while the text on it follows the theme";
export const FIX_HINT =
  "Use the theme's surfaces: var(--bg-card), var(--bg-tertiary) for a second level, var(--bg-overlay) behind a dialog";

//: The surfaces of the old dark theme, as `r, g, b` and as hex.
const SLATE = [
  [2, 6, 23],
  [15, 23, 42],
  [17, 24, 39],
  [26, 26, 46],
  [30, 41, 59],
  [31, 41, 55],
  [51, 65, 85],
  [55, 65, 81],
  [71, 85, 105],
];
const hex = (rgb) => rgb.map((n) => n.toString(16).padStart(2, "0")).join("");
const COLOUR = SLATE.flatMap((rgb) => [`rgba?\\(\\s*${rgb.join("[\\s,]+")}(?!\\d)`, `#${hex(rgb)}(?:[0-9a-f]{2})?(?![0-9a-f])`]).join("|");
//: `background: …`, `background-color: …`, `backgroundColor = …`, `bg-[#1e293b]`, and a component's own
//: property for one (`--panel-bg: …`). One line at a time: a gradient that puts its colours on lines of
//: their own is not seen, and neither is a property whose name doesn't say it is a surface. The value ends at
//: `;`, `}` or the comma before the next key of an object.
const VALUE = `(?:(?!,\\s*['"]?[\\w-]+['"]?\\s*:)[^;}])*?`;
const SURFACE = new RegExp(`(?:(?:background(?:-color|-image|Color)?|--[\\w-]*(?:bg|background|surface)[\\w-]*)['"]?\\s*[:=]${VALUE}|(?<![\\w-])bg-\\[)(?:${COLOUR})`, "gi");
//: A fallback is what shows when a token is missing, not what the theme paints.
const FALLBACK = /(?:var|getCssVar)\(\s*['"]?--[\w-]+['"]?\s*,\s*(?:['"][^'"]*['"]|#[0-9a-f]+|rgba?\([^)]*\))\s*\)/gi;
const LINE_WAIVER = /canonical:\s*ignore\s+ds-fixed-dark-surface\b/;
//: `/*` inside a word is a glob or a MIME type (`image/*`), not the start of a comment.
const COMMENT = /(?<=^|[\s;{}(,>])\/\*[\s\S]*?\*\/|<!--[\s\S]*?-->/g;
const COMMENT_LINE = /^\s*\/\//;
//: Stylesheets under assets/ are where a theme's own colours are written down.
const NOT_READ = /\.(?:test|spec|stories)\.m?[jt]s$|\/__tests__\/|\/src\/assets\/.*\.css$/;

/** Every background in a fixed slate colour in `text`. */
export function findHits(text) {
  const code = text.replace(COMMENT, (m) => m.replace(/[^\n]/g, " ")).split(/\r?\n/);
  return text.split(/\r?\n/).flatMap((line, idx) => {
    if (COMMENT_LINE.test(line) || LINE_WAIVER.test(line)) return [];
    const painted = code[idx].replace(FALLBACK, (m) => " ".repeat(m.length));
    return [...painted.matchAll(SURFACE)].map((m) => ({ idx, col: m.index, line }));
  });
}

export async function check(filePath) {
  if (NOT_READ.test(relPath(filePath))) return [];
  return findHits(await readFile(filePath, "utf-8")).map(({ idx, col, line }) =>
    makeDiagnostic({
      ruleId: RULE_ID,
      issue: ISSUE,
      severity: SEVERITY,
      file: filePath,
      line: idx + 1,
      col,
      message: "this background is dark in every theme -- in the light themes the text on it can't be read",
      snippet: line.trim().slice(0, 120),
      fixHint: FIX_HINT,
    }),
  );
}
