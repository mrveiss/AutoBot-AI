// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// The line scan shared by the ds-*-literal rules (#19907): a value written where a scale token belongs.
import { readFile } from "node:fs/promises";

//: Where the two scales are meant to be used. autobot-plugins is drawn inside the apps.
export const TARGETS = ["autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui/src", "autobot-plugins"];
export const EXTENSIONS = [".vue", ".css", ".scss", ".ts"];

//: A quoted string (kept) or a comment (blanked). A string is matched first so a "/*" in one opens
//: nothing, and "/*" or "//" glued to what precedes it (image/*, https://) is not a comment.
const STRING_OR_COMMENT =
  /("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|(?<![\w/\\*.])\/\*[\s\S]*?\*\/|<!--[\s\S]*?-->|(?<![^\s;{})\]])\/\/[^\n]*/g;
//: Tests write literals on purpose, as the cases a component or a rule must handle.
const TEST_FILE = /\/__tests__\/|\.(?:test|spec)\.ts$/;

/** The text without its comments, every line and column where it was. */
const withoutComments = (text) =>
  text.replace(STRING_OR_COMMENT, (match, string) => string ?? match.replace(/[^\n]/g, " "));

/**
 * Every literal in a file, one entry per occurrence, in file order.
 * `detectors` is a list of `[pattern, isLiteral]`; the pattern's first group is the value. The text
 * is matched as a whole, so a value may stand on the line after its property.
 */
export async function literalsIn(filePath, ruleId, detectors) {
  if (TEST_FILE.test(filePath.split("\\").join("/"))) return [];
  let text;
  try {
    text = await readFile(filePath, "utf-8");
  } catch {
    return [];
  }
  const lineWaiver = new RegExp(`canonical:\\s*ignore\\s+${ruleId}\\b`);
  const lines = text.split(/\r?\n/);
  const code = withoutComments(lines.join("\n"));
  const hits = [];
  for (const [pattern, isLiteral] of detectors) {
    for (const m of code.matchAll(pattern)) {
      const before = code.slice(0, m.index).split("\n");
      const idx = before.length - 1;
      if (isLiteral(m[1]) && !lineWaiver.test(lines[idx])) hits.push({ idx, col: before[idx].length, line: lines[idx] });
    }
  }
  return hits.sort((a, b) => a.idx - b.idx || a.col - b.col);
}
