// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFile } from "node:fs/promises";

import { makeDiagnostic } from "../diagnostic.mjs";
import { relPath } from "../kit.mjs";

export const RULE_ID = "fe-table-lookup-fallback";
export const ISSUE = "#24005";
//: A text rule: it knows a table by its declaration in the same file, or by an UPPER_CASE name that the file does
//: not declare as a list. A list is a literal with nothing called on it: after `.reduce`, and so also after `.map`,
//: the name counts as a table. Left to review: a table reached through a chain the file does not declare
//: (`store.statuses[id]`) or kept in a class field or an object; a literal looked up in place (`{...}[key] ?? x`);
//: a member of the entry (`table[key]?.length ?? 0`); a fallback in another statement (`if (table[key])`,
//: `table[key] ? a : b`); filling a table by such keys (`if (!groups[key]) groups[key] = []`, which
//: `Object.create(null)` makes safe); a lookup in parentheses of its own (`(table[key]) ?? x`); a key whose name
//: ends in `Index`, which is taken for a number; a table typed by the name of a type (`const m: NameMap = x`,
//: `ref<NameMap>(x)`) or returned by a function (`labels = labelMap(t)`); an imported table whose name a function of
//: the same file declares as a list.
export const SEVERITY = "block";
export const TARGETS = ["autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui/src"];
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

//: `const ROWS = [`, `const ROWS: readonly Row[] = [`: a list is read by number. See `listsOf`.
const LIST = /\b(?:const|let)\s+([\w$]+)\s*(?::[^=;]*)?=\s*(?:Object\.freeze\(\s*)?\[/g;
//: What may hold a bracket that closes nothing (a string, a comment, an escape), or else a bracket.
const BRACKET = /'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`|\/\/[^\n]*|\/\*[\s\S]*?\*\/|\\.|[[\]]/g;
//: One step past what may stand between a literal and its member: spaces and the `)` of a wrapper, or a comment.
const GAP = /[\s)]+|\/\*[\s\S]*?\*\/|\/\/[^\n]*/y;

/** Whether a member follows at `at`: `[...].reduce(`, `Object.freeze([...]).map(`, also past a comment. */
function isMemberNext(text, at) {
  GAP.lastIndex = at;
  for (let gap = GAP.exec(text); gap; gap = GAP.exec(text)) at = GAP.lastIndex;
  return text[at] === "." || text.startsWith("?.", at);
}

/** Whether the literal whose `[` is at `open` closes with nothing called on it. */
function isWholeValue(text, open) {
  let depth = 0;
  BRACKET.lastIndex = open;
  for (let m = BRACKET.exec(text); m; m = BRACKET.exec(text)) {
    depth += m[0] === "[" ? 1 : m[0] === "]" ? -1 : 0;
    if (depth === 0) return !isMemberNext(text, BRACKET.lastIndex);
  }
  return false;
}

/** The names `text` declares as a list: what `.reduce` makes of a literal can be a table. */
function listsOf(text) {
  const literals = [...text.matchAll(LIST)].filter((m) => isWholeValue(text, m.index + m[0].length - 1));
  return new Set(literals.map((m) => m[1]));
}

/** The names `text` declares as a plain table. */
function tablesOf(text) {
  return new Set(DECLARATIONS.flatMap((form) => [...text.matchAll(form)].map((m) => m[1])));
}

/** Every lookup in a plain table that relies on `||` or `??` for a missing key. */
export function findHits(text) {
  const tables = tablesOf(text);
  const lists = listsOf(text);
  const lines = text.split("\n");
  return [...text.matchAll(LOOKUP)].flatMap((m) => {
    if (!(tables.has(m[1]) || (UPPER_CASE.test(m[1]) && !lists.has(m[1]))) || FIXED_KEY.test(m[2])) return [];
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
