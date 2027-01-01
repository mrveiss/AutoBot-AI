// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { makeDiagnostic } from "../diagnostic.mjs";
import { readBaseline } from "../kit.mjs";
import { literalsIn } from "../literals.mjs";

export { EXTENSIONS, TARGETS } from "../literals.mjs";
export const RULE_ID = "ds-font-size-literal";
export const ISSUE = "#19907";
//: `block`: every file holding a literal is recorded in the baseline with its count, so any hit is a new one.
export const SEVERITY = "block";
export const DESCRIPTION =
  "a literal absolute font size (rem, px, pt) -- type size is decided by the --text-* / --aui-text-* scale, and a size written in place drifts from the scale around it and ignores the font-size preference";
export const FIX_HINT =
  "Use var(--text-*) in the apps, var(--aui-text-*) in the kit (design-tokens.css / libs/autobot-ui/src/tokens/contract.css). Use the step whose value equals the size; add a step to the scale once, never a number to a file. Relative sizes (em, %) are not covered";

//: A reference to a custom property with no fallback -- the only way a size may be spelled.
const TOKEN_REF = /var\(\s*--[\w-]+\s*\)/g;
//: An absolute length. em and % scale with the parent and have no step, so they are not literals here.
const ABSOLUTE_LENGTH = /\d(?:\.\d+)?(?:rem|px|pt)\b/;

/** A value is a literal when, token references removed, an absolute length is left (a token fallback counts). */
export function isLiteral(value) {
  return ABSOLUTE_LENGTH.test(value.replace(TOKEN_REF, ""));
}

//: A ternary that picks between written numbers: x ? 8 : 10.
const NUMBER_TERNARY = /\?\s*['"`]?\.?\d[\d.]*[a-z]*['"`]?\s*:\s*['"`]?\.?\d/;

/**
 * A script value is a literal when it is a number (a chart or a terminal reads it as pixels), holds a
 * quoted length, or picks between numbers. A number a computation or a fallback merely uses is not.
 */
function isScriptLiteral(value) {
  const rest = value.replace(TOKEN_REF, "").replace(/\d*\.?\d+(?:em|%)/g, "").trim();
  const quotedLength = /['"`]/.test(rest) && ABSOLUTE_LENGTH.test(rest);
  return /^['"`]?\.?\d/.test(rest) || quotedLength || NUMBER_TERNARY.test(rest);
}

const DETECTORS = [
  // CSS: a style block, a style attribute, or CSS text inside a .ts string.
  [/(?<![\w-])font-size\s*:\s*([^;}"'`\n]*)/g, isLiteral],
  // The `font:` shorthand, in CSS and as a canvas or chart option.
  [/(?<![\w-])font\s*:\s*['"`]?([^;}"'`\n]*)/g, isLiteral],
  [/\.font\s*=\s*['"`]([^'"`\n]*)/g, isLiteral],
  // Script and template bindings: fontSize: 14, 'font-size': '11px', el.style.fontSize = '12px'.
  [/(?:(?<![\w-])fontSize|['"]font-size['"])\s*[:=](?!=)\s*([^,;}\n]*)/g, isScriptLiteral],
  // Script calls: setAttribute('font-size', '10'), d3's .attr() and .style().
  [/(?:setAttribute|setProperty|\.attr|\.style)\(\s*['"]font-size['"]\s*,\s*([^)\n]*)/g, isScriptLiteral],
  // SVG: font-size="10" in user units, and the bound :font-size="x ? 8 : 10".
  [/(?<![\w-]):?font-size="([^"\n]*)"/g, isScriptLiteral],
  // Tailwind: text-[13px].
  [/(?<![\w-])text-\[([^\]\n]*)\]/g, isLiteral],
];

const BASELINE_NAME = "ds_font_size_literal.txt";
const BASELINE_PATH = `autobot-frontend/scripts/canonical/baselines/${BASELINE_NAME}`;

/** The recorded files and how many literals each still holds. */
const WAIVED_FILES = readBaseline(BASELINE_NAME);

export const waivedFilesForTest = () => new Map(WAIVED_FILES);

const report = (filePath, line, col, message, snippet) =>
  makeDiagnostic({
    ruleId: RULE_ID,
    issue: ISSUE,
    severity: SEVERITY,
    file: filePath,
    line,
    col,
    message,
    snippet,
    fixHint: FIX_HINT,
  });

/** Why a recorded file no longer matches its entry, or "" when it does. */
function mismatch(recorded, hits) {
  const found = `${recorded} literal font sizes recorded, ${hits.length} found`;
  if (hits.length === 0) return `${found} -- delete the line for this file in ${BASELINE_PATH}`;
  if (hits.length < recorded) return `${found} -- lower its count to ${hits.length} in ${BASELINE_PATH}`;
  if (hits.length === recorded) return "";
  // Which of them is new is not known from a count, so all are named.
  const lines = hits.map((h) => h.idx + 1).join(", ");
  return `${found} on lines ${lines} -- convert the new one; the count in ${BASELINE_PATH} only goes down`;
}

export async function check(filePath) {
  const hits = await literalsIn(filePath, RULE_ID, DETECTORS);
  const norm = filePath.split("\\").join("/");
  const recorded = [...WAIVED_FILES].find(([f]) => norm.endsWith(f))?.[1] ?? 0;
  if (recorded > 0) {
    const message = mismatch(recorded, hits);
    return message ? [report(filePath, (hits[0]?.idx ?? 0) + 1, 0, message, "")] : [];
  }
  return hits.map(({ idx, col, line }) =>
    report(filePath, idx + 1, col, "literal font-size -- use a --text-* / --aui-text-* token", line.trim().slice(0, 120)),
  );
}
