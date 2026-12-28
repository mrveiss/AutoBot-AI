// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFile } from "node:fs/promises";

import { makeDiagnostic } from "../diagnostic.mjs";
import { readBaseline, relPath } from "../kit.mjs";

export const RULE_ID = "ds-error-red-text";
export const ISSUE = "#23967";
//: `block`: the `color:` declarations that were there before are frozen per file in
//: baselines/ds_error_red_text.txt; a file with MORE hits than recorded is reported.
export const SEVERITY = "block";
export const TARGETS = ["autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui/src"];
export const EXTENSIONS = [".vue", ".ts", ".css"];
export const DESCRIPTION =
  "the status red as a text colour -- it is a colour for fills and borders, 3.3:1 to 3.8:1 on the light surfaces where text needs 4.5:1";
export const FIX_HINT =
  "Error words: `text-autobot-error`, or `color: var(--alert-text)` in CSS (`--aui-color-error-text` in the kit). On a status pill: bg-autobot-pill-bad-bg with text-autobot-pill-bad-fg; a card or a row with other words in it: bg-autobot-error-bg";

//: `text-red-600`, `dark:text-red-400`, `text-danger-500`, and `text-autobot-error-hover` and its kind.
//: `text-autobot-error` itself is the readable colour (`--text-color-autobot-error` in both themes).
const UTILITY = /(?<![\w-])text-(?:(?:red|danger|error)-\d+|autobot-error-[a-z]+)(?![\w-])/g;
//: The same red through Tailwind's arbitrary values: `text-(--color-error)`, `text-[var(--color-error-dark)]`.
const ARBITRARY = /(?<![\w-])text-(?:\(|\[(?:color:)?var\()--color-error(?:-[a-z]+)*\)/g;
//: `color: var(--color-error)`, its shades and the kit's name; not `background-color:` or `border-color:`,
//: and not the kit's `-text` (the readable colour) and `-contrast` (the text on a red fill).
const DECLARATION = /(?<![\w-])(?<!text-\[)color\s*:\s*var\(\s*--(?:aui-)?color-error(?!-(?:text|contrast)\b)(?:-[a-z]+)*\s*[,)]/g;
//: `text-autobot-error` and `bg-autobot-pill-bad-bg` are one colour in High Contrast and Mono: invisible words.
//: A state such as `hover:` changes only the words, so it counts too.
const ON_THE_PILL = /^(?=.*(?<![\w:-])bg-autobot-pill-bad-bg(?![\w-])).*?((?<![\w-])text-autobot-error(?![\w-]))/g;
//: A `card` paints its own background in High Contrast, so the pill's background never shows and its white words vanish.
const OPENING_TAG = /<[a-zA-Z][\w-]*(?:\s+[^\s"'<>=]+(?:="[^"]*")?)+\s*\/?>/g;
const CARD_AS_PILL = /(?=[\s\S]*\sclass="(?:[^"]*\s)?card[\s"])[\s\S]*?(?<![\w:-])bg-autobot-pill-bad-bg(?![\w-])/;
const LINE_WAIVER = /canonical:\s*ignore\s+ds-error-red-text\b/;
const COMMENT_LINE = /^\s*(?:\*|\/\/|\/\*|<!--)/;
const NOT_SHIPPED = /\.(?:test|spec|stories)\.m?[jt]s$|\/__tests__\//;

/** The opening tags in `text` that are a card with the pill's background. */
function cardsAsPills(text) {
  if (!text.includes("bg-autobot-pill-bad-bg")) return [];
  return [...text.matchAll(OPENING_TAG)]
    .filter(([tag]) => CARD_AS_PILL.test(tag))
    .map(({ 0: tag, index }) => ({ idx: text.slice(0, index).split("\n").length - 1, col: 0, line: tag.split("\n")[0] }));
}

/** Every use of the status red as a text colour in `text`, and every card with the pill's background. */
export function findHits(text) {
  const words = text.split(/\r?\n/).flatMap((line, idx) => {
    if (COMMENT_LINE.test(line) || LINE_WAIVER.test(line)) return [];
    return [UTILITY, ARBITRARY, DECLARATION, ON_THE_PILL].flatMap((use) => [...line.matchAll(use)]).map((m) => ({ idx, col: m.index, line }));
  });
  return [...words, ...cardsAsPills(text)];
}

export async function check(filePath) {
  const path = relPath(filePath);
  if (NOT_SHIPPED.test(path)) return [];
  // A read that throws is rethrown: returning [] would report a file nobody inspected as clean.
  const hits = findHits(await readFile(filePath, "utf-8"));
  const allowed = readBaseline("ds_error_red_text.txt").get(path) ?? 0;
  return hits.slice(allowed).map(({ idx, col, line }) =>
    makeDiagnostic({
      ruleId: RULE_ID,
      issue: ISSUE,
      severity: SEVERITY,
      file: filePath,
      line: idx + 1,
      col,
      message: "error words that cannot be read in every theme: the status red as a text colour, or the pill's background on a card",
      snippet: line.trim().slice(0, 120),
      fixHint: FIX_HINT,
    }),
  );
}
