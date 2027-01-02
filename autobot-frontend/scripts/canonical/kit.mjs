// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// What the design-system rules need to know about the kit (#17571): the names of
// its components, and the frozen baselines that hold the pre-existing
// population. Derived from the tree each run, never copied into a rule, so a new
// kit component is protected the day it lands.
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { repoRoot } from "./registry.mjs";

export const KIT_COMPONENTS_DIR = "libs/autobot-ui/src/components";
export const KIT_IMPORT_SPECIFIER = "@autobot/ui";

const BASELINE_DIR = join(dirname(fileURLToPath(import.meta.url)), "baselines");

let kitNames;
/** Basenames (`BaseButton.vue`) of every component the kit ships. */
export function kitComponentFiles(root = repoRoot()) {
  if (root !== repoRoot()) return readKit(root);
  kitNames ??= readKit(root);
  return kitNames;
}

function readKit(root) {
  // Stories and tests are not components; a rule that treated them as such would
  // flag every `*.stories.ts` sibling's name.
  const names = readdirSync(join(root, KIT_COMPONENTS_DIR), { withFileTypes: true })
    .filter((e) => e.isFile() && e.name.endsWith(".vue"))
    .map((e) => e.name);
  if (names.length === 0) {
    // An empty kit listing would make every rule below pass vacuously.
    throw new Error(`canonical-check: ${KIT_COMPONENTS_DIR} lists no components -- refusing to report a clean run`);
  }
  return new Set(names);
}

/** A baseline: `path<TAB>count` lines (count defaults to 1), `#` comments. */
export function readBaseline(name) {
  const entries = new Map();
  const text = readFileSync(join(BASELINE_DIR, name), "utf-8");
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const [path, count] = line.split("\t");
    entries.set(path, Number(count ?? 1));
  }
  return entries;
}

//: A comment in CSS, HTML or a script, or what may hold the start of one and is code: a quoted string, and what
//: follows `//` further along a line, which is a comment or an address. Where a quote stands alone, as in prose, a
//: comment on the same line can be read as code: that reports too much and hides nothing.
const TOKEN =
  /(?<comment>^[ \t]*\/\/.*|(?<=^|[\s;:,=?&|{}()\]>])\/\*[\s\S]*?\*\/|<!--[\s\S]*?-->)|(["'`])(?:\\.|(?!\2)[^\\\r\n])*\2|\/\/.*/gm;

/** `text` with its comments blanked to spaces; every other character stays at its place. */
export const withoutComments = (text) =>
  text.replace(TOKEN, (token, comment) => (comment ? comment.replace(/[^\r\n]/g, " ") : token));

/**
 * A global pattern for `property: value`, the value as the first group. It ends at `;`, `}`, or the quote that closes
 * a plain `style` attribute; any other quote is part of it, as in `"font-size: " + "12px"`.
 */
export const declarationOf = (property) =>
  new RegExp(`(?<![\\w-])${property}\\s*:\\s*((?:[^;}"]|"(?<!(?<![\\w.-])style\\s*=\\s*"[^"]*"))*)`, "g");

/**
 * Every match of the (global) `patterns` in `text` outside its comments, as `{ idx, col, line, match }`. A match may
 * reach over a line end; it belongs to the line it begins on. The `waiver` counts on each of its lines.
 */
export function findOutsideComments(text, patterns, waiver) {
  const code = withoutComments(text);
  const lines = text.split(/\r?\n/);
  return patterns
    .flatMap((pattern) => [...code.matchAll(pattern)])
    .map((match) => {
      const before = code.slice(0, match.index).split("\n");
      return { idx: before.length - 1, col: before.at(-1).length, line: lines[before.length - 1], match };
    })
    .filter(({ idx, match }) => !lines.slice(idx, idx + match[0].split("\n").length).some((line) => waiver.test(line)));
}

export const relPath = (file, root = repoRoot()) => {
  const norm = file.split("\\").join("/");
  const r = root.split("\\").join("/");
  return norm.startsWith(`${r}/`) ? norm.slice(r.length + 1) : norm;
};
