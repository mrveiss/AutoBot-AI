// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFile } from "node:fs/promises";

import { makeDiagnostic } from "../diagnostic.mjs";
import { readBaseline, relPath } from "../kit.mjs";

export const RULE_ID = "ds-status-colour-text";
export const ISSUE = "#24016";
//: `block`: the declarations that were there before are frozen per file in
//: baselines/ds_status_colour_text.txt; a file with MORE hits than recorded is reported.
//: Not covered: a colour that script code puts together, fill/stroke, a status colour reached through another
//: custom property. The red has its own check (ds-error-red-text), the numbered palette its own ratchet (#14580).
export const SEVERITY = "block";
export const TARGETS = ["autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui/src"];
export const EXTENSIONS = [".vue", ".ts", ".css"];
export const DESCRIPTION =
  "the status green, amber or blue as a text colour -- they are for fills and borders, 1.9:1 to 3.7:1 on a light card where text needs 4.5:1";
export const FIX_HINT =
  "Words: `text-autobot-success|warning|info`, or `color: var(--ok-fg|--warn-fg|--info-fg)` in CSS (`--aui-color-success-text` and its kind in the kit). On a ground that is dark in every theme: a colour made for it, such as --slm-bar-ok";

//: `text-autobot-success-hover` and its kind. `text-autobot-success` itself is the readable colour
//: (`--text-color-autobot-success` in both themes).
const UTILITY = /(?<![\w-])text-autobot-(?:success|warning|info)-[a-z]+(?![\w-])/g;
//: The same through Tailwind's arbitrary values: `text-(--color-success)`, `text-[var(--color-info-dark)]`.
const ARBITRARY = /(?<![\w-])text-(?:\(|\[(?:color:)?var\()--(?:aui-)?color-(?:success|warning|info)(?!-(?:text|contrast)\b)(?:-[a-z]+)*\)/g;
//: `color: var(--color-success)`, its shades, its older name `--success-color` and the kit's name, also in a
//: style binding; not `background-color:` or `border-color:`, and not `-text` (the readable colour) and
//: `-contrast` (the text on a fill).
const DECLARATION =
  /(?<![\w-])(?<!text-\[)color['"]?\s*:\s*['"]?var\(\s*--(?:(?:aui-)?color-(?:success|warning|info)(?!-(?:text|contrast)\b)(?:-[a-z]+)*|(?:success|warning|info)-color)\s*[,)]/g;
const LINE_WAIVER = /canonical:\s*ignore\s+ds-status-colour-text\b/;
const COMMENT_LINE = /^\s*(?:\*|\/\/|\/\*|<!--)/;
const NOT_SHIPPED = /\.(?:test|spec)\.m?[jt]s$|\/__tests__\//;

/** Every use of a status colour as a text colour in `text`. */
export function findHits(text) {
  return text.split(/\r?\n/).flatMap((line, idx) => {
    if (COMMENT_LINE.test(line) || LINE_WAIVER.test(line)) return [];
    return [UTILITY, ARBITRARY, DECLARATION].flatMap((use) => [...line.matchAll(use)]).map((m) => ({ idx, col: m.index, line }));
  });
}

export async function check(filePath) {
  const path = relPath(filePath);
  if (NOT_SHIPPED.test(path)) return [];
  // A read that throws is rethrown: returning [] would report a file nobody inspected as clean.
  const hits = findHits(await readFile(filePath, "utf-8"));
  const allowed = readBaseline("ds_status_colour_text.txt").get(path) ?? 0;
  return hits.slice(allowed).map(({ idx, col, line }) =>
    makeDiagnostic({
      ruleId: RULE_ID,
      issue: ISSUE,
      severity: SEVERITY,
      file: filePath,
      line: idx + 1,
      col,
      message: "a status colour colours text here -- it is too light to read on the light surfaces",
      snippet: line.trim().slice(0, 120),
      fixHint: FIX_HINT,
    }),
  );
}
