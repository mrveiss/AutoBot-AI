// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { collectTargetFiles, repoRoot, ruleAppliesTo, runRules } from "../registry.mjs";
import * as rule from "../rules/ds_error_red_text.mjs";

const root = repoRoot();
const count = (text) => rule.findHits(text).length;

describe("ds-error-red-text (#23967)", () => {
  it("TRIPS on a planted file (the control)", async () => {
    const dir = mkdtempSync(join(tmpdir(), "ds-error-red-"));
    const planted = join(dir, "Planted.vue");
    writeFileSync(planted, '<template>\n  <p class="text-red-600">x</p>\n</template>\n', "utf-8");
    const found = await rule.check(planted);
    rmSync(dir, { recursive: true });
    expect(found.map((d) => [d.line, d.severity])).toEqual([[2, "block"]]);
  });

  it.each([
    ["a numbered red", "text-red-600"],
    ["its dark variant", "dark:text-red-400"],
    ["a numbered danger", "hover:text-danger-500"],
    ["a shade of the error token", "text-autobot-error-hover"],
    ["the token in CSS", "color: var(--color-error);"],
    ["the token on a line of its own", "color:\n  var(--color-error);"],
    ["the token behind a comment", "/* the words */ color: var(--color-error);"],
    ["the token with a fallback", "color: var(--color-error, #f00)"],
    ["a shade in CSS", "color: var(--color-error-dark);"],
    ["its older name", "color: var(--color-danger);"],
    ["the kit's name", "color: var(--aui-color-error);"],
    ["a longer shade in CSS", "color: var(--color-error-bg-hover);"],
    ["a numbered shade in CSS", "color: var(--color-danger-alpha-10);"],
    ["an arbitrary value", "text-(--color-error)"],
    ["an arbitrary value with a numbered shade", "text-(--color-error-300)"],
    ["an arbitrary value with the kit's name", "text-[var(--aui-color-error)]"],
    ["an arbitrary value with a fallback", "text-[var(--color-error,#f00)]"],
    ["an arbitrary value in brackets", "text-[var(--color-error-dark)]"],
    ["an arbitrary value with its type, once", "text-[color:var(--color-error)]"],
    ["an arbitrary property", "[color:var(--color-error)]"],
    ["the readable utility on the status pill, where both are one colour", "text-autobot-error bg-autobot-pill-bad-bg"],
    ["it on hover only", "bg-autobot-pill-bad-bg hover:text-autobot-error"],
    ["a card with the pill's background", `<div v-if="a > b" class="card p-4">\n<div\n  class="card p-4"\n  :class="ok ? '' : 'bg-autobot-pill-bad-bg'"\n>`],
  ])("TRIPS on %s", (_name, text) => {
    expect(count(text)).toBe(1);
  });

  it.each([
    ["the readable utility", "text-autobot-error"],
    ["it with the pill on hover only", "text-autobot-error hover:bg-autobot-pill-bad-bg hover:text-autobot-pill-bad-fg"],
    ["the pill's own pair", "bg-autobot-pill-bad-bg text-autobot-pill-bad-fg"],
    ["a pill inside a card", '<div class="card">\n<span class="bg-autobot-pill-bad-bg text-autobot-pill-bad-fg">'],
    ["a card that turns into the pill on hover", '<div class="card hover:bg-autobot-pill-bad-bg">'],
    ["the readable colour", "color: var(--alert-text);"],
    ["the kit's readable colour", "color: var(--aui-color-error-text);"],
    ["the kit's readable colour as an arbitrary value", "text-[var(--aui-color-error-text)]"],
    ["the text on a red fill", "color: var(--aui-color-error-contrast);"],
    ["a fill", "background-color: var(--color-error);"],
    ["a border", "border-color: var(--color-error); border: 1px solid var(--color-error)"],
    ["a background utility", "bg-red-500/10 border-red-500/20"],
    ["a comment", "/* was text-red-600 */"],
    ["a waived line", "'text-red-400' // canonical: ignore ds-error-red-text (black in every theme)"],
  ])("PASSES on %s", (_name, text) => {
    expect(count(text)).toBe(0);
  });

  it("covers both apps and the kit, and leaves tests out", async () => {
    for (const tree of ["autobot-frontend", "autobot-slm-frontend", "libs/autobot-ui"]) {
      expect(ruleAppliesTo(rule, `${tree}/src/components/X.vue`)).toBe(true);
    }
    const spec = join(root, "autobot-frontend/scripts/canonical/__tests__/ds_error_red_text.test.mjs");
    expect(count(readFileSync(spec, "utf-8"))).toBeGreaterThan(0);
    expect(await rule.check(spec)).toEqual([]);
  });

  it("both apps give text-autobot-error the readable colour", () => {
    for (const theme of [
      "autobot-frontend/src/assets/tailwind.css",
      "autobot-slm-frontend/src/assets/styles/slm-scheme.css",
    ]) {
      expect(readFileSync(join(root, theme), "utf-8")).toMatch(/^\s*--text-color-autobot-error: var\(--alert-text\);/m);
    }
  });
});

describe("the whole tree (#23967)", () => {
  it("is clean, with no list of exceptions", async () => {
    const files = await collectTargetFiles([rule]);
    expect(files.length).toBeGreaterThan(1000);
    expect(await runRules([rule], files)).toEqual([]);
  });
});
