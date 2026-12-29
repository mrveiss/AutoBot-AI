// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { collectTargetFiles, repoRoot, ruleAppliesTo, runRules, unreachableTargets } from "../registry.mjs";
import * as rule from "../rules/ds_status_colour_text.mjs";

const root = repoRoot();
const count = (text) => rule.findHits(text).length;

describe("ds-status-colour-text (#24016)", () => {
  it("TRIPS on a planted file (the control)", async () => {
    const dir = mkdtempSync(join(tmpdir(), "ds-status-colour-"));
    const planted = join(dir, "Planted.vue");
    writeFileSync(planted, "<style>\n.saved {\n  color: var(--color-success);\n}\n</style>\n", "utf-8");
    const found = await rule.check(planted);
    rmSync(dir, { recursive: true });
    expect(found.map((d) => [d.line, d.severity])).toEqual([[3, "block"]]);
  });

  it.each([
    ["the green in CSS", "color: var(--color-success);"],
    ["the green on a line of its own", "color:\n  var(--color-success);"],
    ["the blue behind a comment", "/* the words */ color: var(--color-info);"],
    ["the amber with a fallback", "color: var(--color-warning, #f39c12)"],
    ["the blue with a token for a fallback", "color: var(--color-info, var(--color-primary));"],
    ["a shade in CSS", "color: var(--color-warning-darker);"],
    ["its older name", "color: var(--warning-color);"],
    ["the kit's name", "color: var(--aui-color-success);"],
    ["a style binding", ":style=\"{ color: 'var(--color-warning-light)' }\""],
    ["a shade of the utility", "text-autobot-warning-hover"],
    ["an arbitrary value", "text-(--color-info)"],
    ["an arbitrary value in brackets", "text-[var(--color-success-dark)]"],
    ["an arbitrary value with a fallback", "text-[var(--color-warning,#f59e0b)]"],
    ["a declaration over two lines", "color:\n    var(--color-success);"],
    ["the universal selector", "* { color: var(--color-info); }"],
    ["a declaration after a comment", "/* saved */ color: var(--color-success);"],
    ["an arbitrary value of the older name", "text-(--success-color)"],
    ["an arbitrary value with its type, once", "text-[color:var(--aui-color-info)]"],
  ])("TRIPS on %s", (_name, text) => {
    expect(count(text)).toBe(1);
  });

  it.each([
    ["the readable utilities", "text-autobot-success text-autobot-warning text-autobot-info"],
    ["the readable colours", "color: var(--ok-fg); color: var(--warn-fg); color: var(--info-fg)"],
    ["the kit's readable colour", "color: var(--aui-color-success-text); text-[var(--aui-color-info-text)]"],
    ["the text on a fill", "color: var(--aui-color-warning-contrast);"],
    ["a fill", "background-color: var(--color-success); background: var(--color-info-bg)"],
    ["a border", "border-color: var(--color-warning); border: 1px solid var(--color-info)"],
    ["a background utility", "bg-autobot-success-bg border-autobot-warning"],
    ["a comment", "/* was color: var(--color-success) */"],
    ["a comment over two lines", "/* was\n   color: var(--color-success) */"],
    ["a comment of a script", "  // was color: var(--color-success)"],
    ["a waived line", "color: var(--color-info); /* canonical: ignore ds-status-colour-text (a drawing) */"],
  ])("PASSES on %s", (_name, text) => {
    expect(count(text)).toBe(0);
  });

  it("covers both apps and the kit, and leaves tests out", async () => {
    for (const tree of ["autobot-frontend", "autobot-slm-frontend", "libs/autobot-ui"]) {
      expect(ruleAppliesTo(rule, `${tree}/src/components/X.vue`)).toBe(true);
    }
    const spec = join(root, "autobot-frontend/scripts/canonical/__tests__/ds_status_colour_text.test.mjs");
    expect(count(readFileSync(spec, "utf-8"))).toBeGreaterThan(0);
    expect(await rule.check(spec)).toEqual([]);
  });

  it.each([
    ["success", "ok"],
    ["warning", "warn"],
    ["info", "info"],
  ])("both apps give text-autobot-%s the readable colour", (utility, status) => {
    for (const theme of ["autobot-frontend/src/assets/tailwind.css", "autobot-slm-frontend/src/assets/styles/slm-scheme.css"]) {
      expect(readFileSync(join(root, theme), "utf-8")).toContain(`--text-color-autobot-${utility}: var(--${status}-fg);`);
    }
  });
});

describe("the whole tree (#24016)", () => {
  it("is clean, with no list of exceptions", async () => {
    expect(await unreachableTargets([rule])).toEqual([]);
    expect(existsSync(join(root, "autobot-frontend/scripts/canonical/baselines/ds_status_colour_text.txt"))).toBe(false);
    const files = await collectTargetFiles([rule]);
    expect(files.length).toBeGreaterThan(1000);
    expect(await runRules([rule], files)).toEqual([]);
  });
});
