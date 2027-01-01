// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { makeDiagnostic } from "../diagnostic.mjs";
import { literalsIn } from "../literals.mjs";

export { EXTENSIONS, TARGETS } from "../literals.mjs";
export const RULE_ID = "ds-z-index-literal";
export const ISSUE = "#19907";
//: `block`: the tree holds no literal and there is no list of excused files, so any hit is a new one.
export const SEVERITY = "block";
export const DESCRIPTION =
  "a literal z-index value -- layering is decided by the --z-* / --aui-z-* scale, and a number written in place cannot be compared with the layers around it";
export const FIX_HINT =
  "Use var(--z-*) in the apps or var(--aui-z-*) in the kit (design-tokens.css / libs/autobot-ui/src/tokens/contract.css), and z-(--z-*) as a Tailwind class. For a local stacking tier use --z-raised / --aui-z-raised; add a new token to the scale once, never a number to a file";

//: The only tokens a z-index may be built from.
const TOKEN_REF = /var\(\s*--(?:aui-)?z-[\w-]+\s*\)/g;
//: A number that is not part of a name, so `layer2` is not one.
const NUMBER = /(?<![\w$.-])-?\d/;

/** A CSS value is a literal unless every part of it is a z token reference. */
export function isLiteral(value) {
  const rest = value.replace(TOKEN_REF, "").replace(/!important|calc|[()\s]/g, "");
  return /\d/.test(rest) || /var/.test(rest) || /[+*/-]/.test(rest);
}

/** A script value is a literal when a number is written into it; a computed name is not. */
const isScriptLiteral = (value) => NUMBER.test(value.replace(TOKEN_REF, ""));

const DETECTORS = [
  // CSS: a style block, a style attribute, or CSS text inside a .ts string.
  [/(?<![\w-])z-index\s*:\s*([^;}"'`\n]*)/g, isLiteral],
  // Script and template bindings: zIndex: 5, 'z-index': '5', el.style.zIndex = 5.
  [/(?:(?<![\w-])zIndex|['"]z-index['"])\s*[:=](?!=)\s*([^,;}\n]*)/g, isScriptLiteral],
  [/setProperty\(\s*['"]z-index['"]\s*,\s*([^)\n]*)/g, isScriptLiteral],
  // Tailwind: z-50, -z-10 and an arbitrary z-[...].
  [/(?<![\w-])-?z-(\d+)(?![\w-])/g, () => true],
  [/(?<![\w-])-?z-\[([^\]\n]*)\]/g, isLiteral],
];

export async function check(filePath) {
  const hits = await literalsIn(filePath, RULE_ID, DETECTORS);
  return hits.map(({ idx, col, line }) =>
    makeDiagnostic({
      ruleId: RULE_ID,
      issue: ISSUE,
      severity: SEVERITY,
      file: filePath,
      line: idx + 1,
      col,
      message: "literal z-index -- use a --z-* / --aui-z-* token",
      snippet: line.trim().slice(0, 120),
      fixHint: FIX_HINT,
    }),
  );
}
