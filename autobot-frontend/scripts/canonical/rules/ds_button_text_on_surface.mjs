// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFile } from "node:fs/promises";

import { makeDiagnostic } from "../diagnostic.mjs";
import { relPath } from "../kit.mjs";

export const RULE_ID = "ds-button-text-on-surface";
export const ISSUE = "#24096";
export const SEVERITY = "block";
export const TARGETS = ["autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui/src"];
export const EXTENSIONS = [".vue", ".css"];
export const DESCRIPTION =
  "text in the colour for filled buttons on a surface of the theme -- it nearly has the colour of what is behind it";
export const FIX_HINT = "Use the theme's text colours: var(--text-primary), var(--text-secondary) or var(--text-tertiary)";

//: One CSS rule: what is between a pair of braces that holds no other pair. Only a rule that names both the text
//: colour and the background is judged; text on a surface that another rule paints is not seen.
const RULE = /\{([^{}]*)\}/g;
const INK = /(?<![\w-])color\s*:\s*var\(\s*--text-on-primary\b/;
const SURFACE = /(?<![\w-])background(?:-color)?\s*:\s*var\(\s*--(?:bg-(?!button|overlay)|surface-|card-bg|input-bg)/;
const COMMENT = /\/\*[\s\S]*?\*\//g;
const NOT_READ = /\.(?:test|spec|stories)\.m?[jt]s$|\/__tests__\/|\/src\/assets\/.*\.css$/;

/** Every rule in `text` that puts the button text colour on a surface of the theme. */
export function findHits(text) {
  const code = text.replace(COMMENT, (m) => m.replace(/[^\n]/g, " "));
  return [...code.matchAll(RULE)].flatMap((rule) => {
    const ink = INK.exec(rule[1]);
    if (!ink || !SURFACE.test(rule[1])) return [];
    const before = code.slice(0, rule.index + 1 + ink.index).split("\n");
    return [{ idx: before.length - 1, col: before.at(-1).length, line: text.split("\n")[before.length - 1] }];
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
      message: "this is the text colour for a filled button, but the background is a surface of the theme",
      snippet: line.trim().slice(0, 120),
      fixHint: FIX_HINT,
    }),
  );
}
