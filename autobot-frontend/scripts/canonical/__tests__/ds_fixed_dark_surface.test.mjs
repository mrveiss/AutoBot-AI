// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { collectTargetFiles, repoRoot, ruleAppliesTo, runRules } from "../registry.mjs";
import * as rule from "../rules/ds_fixed_dark_surface.mjs";

const root = repoRoot();
const count = (text) => rule.findHits(text).length;

describe("ds-fixed-dark-surface (#24014)", () => {
  it("TRIPS on a planted panel (the control)", async () => {
    const dir = mkdtempSync(join(tmpdir(), "ds-dark-surface-"));
    const planted = join(dir, "Planted.vue");
    writeFileSync(planted, "<style scoped>\n.panel {\n  background: rgba(30, 41, 59, 0.5);\n}\n</style>\n", "utf-8");
    const found = await rule.check(planted);
    rmSync(dir, { recursive: true });
    expect(found.map((d) => [d.line, d.severity])).toEqual([[3, "block"]]);
  });

  it.each([
    ["a translucent slate", "background: rgba(17, 24, 39, 0.8);"],
    ["the space-separated form", "background-color: rgb(30 41 59 / 50%);"],
    ["a hex slate", "background: #1E293B;"],
    ["a hex slate with alpha", "background-color: #1e293bcc;"],
    ["a gradient on one line", "background: linear-gradient(135deg, rgba(51, 65, 85, 0.5), transparent);"],
    ["a style in a script", "backgroundColor: '#0f172a',"],
    ["an assignment in a script", "sprite.backgroundColor = 'rgba(15, 23, 42, 0.75)'"],
    ["a property of the component's own", "--panel-bg: #1e293b;"],
    ["a rule behind a comment", "/* panel */ .card { background: #1e293b; }"],
    ["the rule for every element", "* { background: #1e293b; }"],
    ["a rule after a MIME type", "accept: 'image/*',\nbackground: '#1e293b', /* dark */"],
    ["a second layer behind a comma", "background: url(a.png), #1e293b;"],
    ["an arbitrary value", 'class="p-2 bg-[#1f2937]"'],
  ])("TRIPS on %s", (_name, text) => {
    expect(count(text)).toBe(1);
  });

  it.each([
    ["a surface of the theme", "background: var(--bg-card);"],
    ["the fallback of a token", "background: var(--bg-card, #1e293b);"],
    ["the fallback of a token read in a script", "backgroundColor: getCssVar('--bg-card', '#1e293b')"],
    ["the same colour as text", "color: #1e293b;"],
    ["the same colour as a shadow", "box-shadow: 0 1px 2px rgba(15, 23, 42, 0.1);"],
    ["a colour that only starts the same", "background: rgba(15, 23, 420, 0.1);"],
    ["a comment", "/* background: #1e293b */"],
    ["a comment over several lines", "/*\n * .card { background: #1e293b }\n   background: #1e293b;\n */"],
    ["a comment in a template", "<!-- <i style=\"background: #1e293b\" />\n<i style=\"background: #1e293b\" /> -->"],
    ["a comment in a script", "// background: '#1e293b'"],
    ["the text colour behind a background", "{ background: 'var(--bg-card)', color: '#1e293b' }"],
    ["the next rule on the same line", ".a { background: none } .b { color: #1e293b }"],
    ["a waived line", "background: #0f172a; /* canonical: ignore ds-fixed-dark-surface (a terminal) */"],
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
