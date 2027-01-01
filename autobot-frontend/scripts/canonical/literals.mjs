// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// The line scan shared by the ds-*-literal rules (#19907): a value written where a scale token belongs.
import { readFile } from "node:fs/promises";

//: Where the two scales are meant to be used. autobot-plugins is drawn inside the apps.
export const TARGETS = ["autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui/src", "autobot-plugins"];
export const EXTENSIONS = [".vue", ".css", ".scss", ".ts"];

const COMMENT_LINE = /^\s*(?:\*|\/\/|\/\*|<!--)/;
//: Tests write literals on purpose, as the cases a component or a rule must handle.
const TEST_FILE = /\/__tests__\/|\.(?:test|spec)\.ts$/;

/**
 * Every literal in a file, one entry per occurrence.
 * `detectors` is a list of `[pattern, isLiteral]`; the pattern's first group is the value.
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
  const hits = [];
  text.split(/\r?\n/).forEach((line, idx) => {
    if (COMMENT_LINE.test(line) || lineWaiver.test(line)) return;
    for (const [pattern, isLiteral] of detectors) {
      for (const m of line.matchAll(pattern)) {
        if (isLiteral(m[1])) hits.push({ idx, col: m.index, line });
      }
    }
  });
  return hits;
}
