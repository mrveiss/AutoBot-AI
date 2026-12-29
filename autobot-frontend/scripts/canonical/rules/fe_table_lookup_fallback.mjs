// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFile } from "node:fs/promises";

import { makeDiagnostic } from "../diagnostic.mjs";
import { relPath } from "../kit.mjs";

export const RULE_ID = "fe-table-lookup-fallback";
export const ISSUE = "#24005";
//: A text rule: it knows a table by its declaration in the same file, or by an UPPER_CASE name. Left to review: a
//: table reached through a chain the file does not declare (`store.statuses[id]`) or kept in a class field or an
//: object; a literal looked up in place (`{...}[key] ?? x`); a member of the entry (`table[key]?.length ?? 0`); a
//: fallback in another statement (`if (table[key])`, `table[key] ? a : b`); filling a table by such keys
//: (`if (!groups[key]) groups[key] = []`, which `Object.create(null)` makes safe); a lookup in parentheses of its
//: own (`(table[key]) ?? x`); a key whose name ends in `Index`, which is taken for a number.
export const SEVERITY = "block";
//: The components and the configuration of the main app follow in the second part of #24005.
export const TARGETS = [
  "autobot-frontend/src/composables",
  "autobot-frontend/src/constants",
  "autobot-frontend/src/models",
  "autobot-frontend/src/utils",
  "autobot-frontend/src/views",
  "autobot-slm-frontend/src",
  "libs/autobot-ui/src",
];
export const EXTENSIONS = [".vue", ".ts", ".js"];
export const DESCRIPTION =
  "`table[key] ?? fallback` on a plain table -- for a key such as \"constructor\" it finds what every object inherits and skips the fallback";
export const FIX_HINT = "ownValue(table, key, fallback) from @autobot/ui; to fill a table by such keys, start from Object.create(null)";

const WRAPPER = String.raw`(?:(?:computed|ref|shallowRef|reactive|Object\.freeze)\s*(?:<[^=;(){}]*>)?\(\s*(?:\(\)(?::[^=]*)?\s*=>\s*\(\s*)?)?`;
//: `const labels = {`, `const labels: Record<...> = {`, `const labels = computed(() => ({`.
const LITERAL_TABLE = new RegExp(String.raw`\b(?:const|let)\s+([\w$]+)\s*(?::[^=;]*)?=\s*${WRAPPER}\{`, "g");
//: `Record<...>` with up to three levels of type arguments, and not a list of such tables.
const RECORD = String.raw`Record<(?:[^<>]|<(?:[^<>]|<[^<>]*>)*>)*>(?!\s*\[\])`;
//: A variable, a prop or a parameter with a `Record` type, also inside `ref<Record<...>>`.
const RECORD_TYPE = new RegExp(
  String.raw`([\w$]+)\s*(?:\?\s*)?:\s*(?:(?:Readonly|Partial|Ref|ComputedRef)<\s*)*${RECORD}`,
  "g",
);
const RECORD_ARGUMENT = new RegExp(
  String.raw`\b(?:const|let)\s+([\w$]+)\s*=\s*[\w$.]+<\s*(?:(?:Readonly|Partial)<\s*)*${RECORD}`,
  "g",
);
const INDEXED_TYPE = /([\w$]+)\s*(?:\?\s*)?:\s*\{\s*\[\s*\w+\s*:\s*string\s*\]/g;
const DECLARATIONS = [LITERAL_TABLE, RECORD_TYPE, RECORD_ARGUMENT, INDEXED_TYPE];

//: `table[key]`, `table.value[key]!`, `(table as T)[key]`, `table?.[key]`, followed by `||`, `??`, `||=` or `??=`.
const LOOKUP =
  /([\w$]+)(?:\.value)?(?:\s+as\s[^)[\]]+\))?(?:\?\.)?\[((?:[^[\]]|\[[^[\]]*\])+)\]!?\s*(?:\|\||\?\?)/g;
const UPPER_CASE = /^_?[A-Z][A-Z0-9_]+$/;
//: A number or a fixed name is no key from outside.
const FIXED_KEY = /^\s*(?:\d+|'[^']*'|"[^"]*"|[\w$.]*(?:[iI]ndex|\.length\s*-\s*1)(?:\.value)?)\s*$/;
const LINE_WAIVER = /canonical:\s*ignore\s+fe-table-lookup-fallback\b/;
const COMMENT_LINE = /^\s*(?:\*|\/\/|\/\*|<!--)/;
const NOT_SHIPPED = /\.(?:test|spec|stories|examples)\.m?[jt]s$|\/__tests__\/|\/src\/test\/|\/generated\/|\/_generated\//;

/** The names `text` declares as a plain table. */
function tablesOf(text) {
  return new Set(DECLARATIONS.flatMap((form) => [...text.matchAll(form)].map((m) => m[1])));
}

/** Every lookup in a plain table that relies on `||` or `??` for a missing key. */
export function findHits(text) {
  const tables = tablesOf(text);
  const lines = text.split("\n");
  return [...text.matchAll(LOOKUP)].flatMap((m) => {
    if (!(tables.has(m[1]) || UPPER_CASE.test(m[1])) || FIXED_KEY.test(m[2])) return [];
    const before = text.slice(0, m.index).split("\n");
    const idx = before.length - 1;
    if (COMMENT_LINE.test(lines[idx]) || LINE_WAIVER.test(lines[idx])) return [];
    return [{ idx, col: before.at(-1).length, line: lines[idx] }];
  });
}

export async function check(filePath) {
  if (NOT_SHIPPED.test(relPath(filePath))) return [];
  // A read that throws is rethrown: returning [] would report a file nobody inspected as clean.
  const hits = findHits(await readFile(filePath, "utf-8"));
  return hits.map(({ idx, col, line }) =>
    makeDiagnostic({
      ruleId: RULE_ID,
      issue: ISSUE,
      severity: SEVERITY,
      file: filePath,
      line: idx + 1,
      col,
      message: "a table lookup whose fallback is skipped for a name every object inherits",
      snippet: line.trim().slice(0, 120),
      fixHint: FIX_HINT,
    }),
  );
}
