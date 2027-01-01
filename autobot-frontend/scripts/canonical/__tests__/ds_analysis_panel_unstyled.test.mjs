// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { collectTargetFiles, repoRoot, runRules } from "../registry.mjs";
import * as rule from "../rules/ds_analysis_panel_unstyled.mjs";

const root = repoRoot();
const LOADED = '<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>';

async function messages(sfc) {
  const dir = mkdtempSync(join(tmpdir(), "ds-panel-"));
  const planted = join(dir, "Planted.vue");
  writeFileSync(planted, sfc, "utf-8");
  try {
    return (await rule.check(planted)).map((d) => [d.line, d.message.match(/`(.+?)`/)[1]]);
  } finally {
    rmSync(dir, { recursive: true });
  }
}

const panel = (body, style = "") => `<template>\n  ${body}\n</template>\n${style}\n`;

describe("ds-analysis-panel-unstyled (#24015)", () => {
  it("TRIPS on a planted panel that only borrows the class names (the control)", async () => {
    expect(await messages(panel('<button class="refresh-btn">x</button>'))).toEqual([[2, ".refresh-btn"]]);
  });

  it("TRIPS on a class that is bound", async () => {
    expect(await messages(panel(`<div :class="['summary-card', { open }]" />`))).toEqual([[2, ".summary-card"]]);
  });

  it("TRIPS on a class that is the key of an object", async () => {
    expect(await messages(panel('<div :class="{ muted, [kind]: true }" /><i :class="{ \'list-item\': x }" />'))).toEqual([[2, ".muted"], [2, ".list-item"]]);
  });

  it("TRIPS on attributes in single quotes", async () => {
    expect(await messages(panel(`<b class='refresh-btn' /><i :class='["list-item"]' />`))).toEqual([[2, ".refresh-btn"], [2, ".list-item"]]);
  });

  it("TRIPS when the shared stylesheet is commented out", async () => {
    expect(await messages(panel('<b class="refresh-btn" />', `<!-- ${LOADED} -->`))).toEqual([[2, ".refresh-btn"]]);
  });

  it("TRIPS on the class that is left when the panel styles another one itself", async () => {
    const own = "<style scoped>\n.summary-card { padding: 0; }\n</style>";
    expect(await messages(panel('<div class="summary-card"><b class="summary-value" /></div>', own))).toEqual([[2, ".summary-value"]]);
  });

  it.each([
    ["the shared stylesheet is loaded", panel('<button class="refresh-btn">x</button>', LOADED)],
    ["the panel has its own rule", panel('<i class="summary-card" />', "<style scoped>\n.x .summary-card { padding: 0; }\n</style>")],
    ["the class is only compared with", panel(`<i :class="{ mine: tab === 'list-item' }" />`)],
    ["the class is commented out", panel('<!-- <i class="list-item" /> -->')],
    ["the class is only a state there", panel('<i class="mine critical" />')],
    ["the class is only styled inside another one there", panel('<i class="section-content" />')],
    ["the class is the panel's own", panel('<i class="nobody-else-has-this" />')],
  ])("PASSES when %s", async (_name, sfc) => {
    expect(await messages(sfc)).toEqual([]);
  });

  it("reads the class names out of the stylesheet, not its comments or numbers", () => {
    expect([...rule.leadingClasses("/* .gone {} */\n.a, .b.c {}\n@media (x) {\n  .d .e { margin: 0.5em; }\n}")]).toEqual(["a", "b", "d"]);
    expect(rule.leadingClasses(readFileSync(join(root, rule.SHARED_STYLESHEET), "utf-8")).size).toBeGreaterThan(20);
  });

  it("finds nothing in the panels as they are", async () => {
    const files = await collectTargetFiles([rule], root);
    expect(files.length).toBeGreaterThan(30);
    expect(await runRules([rule], files, root)).toEqual([]);
  });
});
