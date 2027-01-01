// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { collectTargetFiles, repoRoot, ruleAppliesTo, runRules } from "../registry.mjs";
import * as rule from "../rules/ds_button_text_on_surface.mjs";

const root = repoRoot();
const count = (text) => rule.findHits(text).length;

describe("ds-button-text-on-surface (#24096)", () => {
  it("TRIPS on a planted form field (the control)", async () => {
    const dir = mkdtempSync(join(tmpdir(), "ds-button-text-"));
    const planted = join(dir, "Planted.vue");
    const css = ".field {\n  background: var(--bg-tertiary-alpha);\n  color: var(--text-on-primary);\n}";
    writeFileSync(planted, `<style scoped>\n${css}\n</style>\n`, "utf-8");
    const found = await rule.check(planted);
    rmSync(dir, { recursive: true });
    expect(found.map((d) => [d.line, d.severity])).toEqual([[4, "block"]]);
  });

  it.each([
    ["the colour before the background", "a { color: var(--text-on-primary); background-color: var(--bg-card); }"],
    ["a rule in a media query", "@media print { a { background: var(--surface-2); color: var(--text-on-primary); } }"],
  ])("TRIPS on %s", (_name, text) => {
    expect(count(text)).toBe(1);
  });

  it.each([
    ["a filled button", "a { background: var(--color-primary); color: var(--text-on-primary); }"],
    ["a button and the dark layer over a picture", "a { background: var(--bg-button-primary); color: var(--text-on-primary); } b { background: var(--bg-overlay); color: var(--text-on-primary); }"],
    ["the theme's own text colour", "a { background: var(--bg-card); color: var(--text-primary); }"],
    ["the same colour as a border", "a { background: var(--bg-card); border-color: var(--text-on-primary); }"],
    ["two rules next to each other", "a { background: var(--bg-card); } b { color: var(--text-on-primary); }"],
    ["a comment", "/* a { background: var(--bg-card); color: var(--text-on-primary); } */"],
  ])("PASSES on %s", (_name, text) => {
    expect(count(text)).toBe(0);
  });

  it("covers both apps and the kit, and finds nothing there", async () => {
    const files = await collectTargetFiles([rule], root);
    for (const tree of ["autobot-frontend/src/", "autobot-slm-frontend/src/", "libs/autobot-ui/src/"]) {
      expect(files.some((f) => f.startsWith(join(root, tree)) && ruleAppliesTo(rule, f.slice(root.length + 1)))).toBe(true);
    }
    expect(await runRules([rule], files, root)).toEqual([]);
  });
});
