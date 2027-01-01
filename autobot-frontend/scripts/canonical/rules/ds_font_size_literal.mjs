// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { makeDiagnostic } from "../diagnostic.mjs";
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

/** A script value may also be a bare number, which a chart or a terminal reads as pixels. */
function isScriptLiteral(value) {
  const rest = value.replace(TOKEN_REF, "").replace(/\d*\.?\d+(?:em|%)/g, "");
  return /(?<![\w$.-])\.?\d/.test(rest);
}

const DETECTORS = [
  // CSS: a style block, a style attribute, or CSS text inside a .ts string.
  [/(?<![\w-])font-size\s*:\s*([^;}"'`]*)/g, isLiteral],
  // The `font:` shorthand, in CSS and as a canvas or chart option.
  [/(?<![\w-])font\s*:\s*['"`]?([^;}"'`\n]*)/g, isLiteral],
  [/\.font\s*=\s*['"`]([^'"`\n]*)/g, isLiteral],
  // Script and template bindings: fontSize: 14, 'font-size': '11px', el.style.fontSize = '12px'.
  [/(?:(?<![\w-])fontSize|['"]font-size['"])\s*[:=](?!=)\s*([^,;}\n]*)/g, isScriptLiteral],
  // SVG: font-size="10", in user units.
  [/(?<![\w-]):?font-size="'?([\d.]+(?:rem|px|pt)?)'?"/g, () => true],
  // Tailwind: text-[13px].
  [/(?<![\w-])text-\[([^\]]*)\]/g, isLiteral],
];

const BASELINE = fileURLToPath(new URL("../baselines/ds_font_size_literal.txt", import.meta.url));

/** The recorded files and how many literals each still holds. */
const WAIVED_FILES = new Map(
  readFileSync(BASELINE, "utf-8")
    .split("\n")
    .filter((line) => line.trim() && !line.startsWith("#"))
    .map((line) => line.split("\t"))
    .map(([file, count]) => [file, Number(count)]),
);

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

export async function check(filePath) {
  const hits = await literalsIn(filePath, RULE_ID, DETECTORS);
  const norm = filePath.split("\\").join("/");
  const recorded = [...WAIVED_FILES].find(([f]) => norm.endsWith(f))?.[1] ?? 0;
  // The list only shrinks: a file holding fewer than recorded must lower its count in the same change.
  if (hits.length < recorded) {
    const message = `${recorded} literal font sizes recorded, ${hits.length} found -- lower the entry in ${RULE_ID}'s baseline`;
    return [report(filePath, 1, 0, message, "")];
  }
  return hits
    .slice(recorded)
    .map(({ idx, col, line }) =>
      report(filePath, idx + 1, col, "literal font-size -- use a --text-* / --aui-text-* token", line.trim().slice(0, 120)),
    );
}
