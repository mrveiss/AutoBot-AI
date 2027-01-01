// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { execSync } from "node:child_process";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { repoRoot, ruleAppliesTo } from "../registry.mjs";
import * as rule from "../rules/ds_z_index_literal.mjs";

//: Reach floors per tree: a sweep that read fewer files than this proves nothing about that tree.
const FLOORS = {
  "autobot-frontend/src": 500,
  "autobot-slm-frontend/src": 50,
  "libs/autobot-ui/src": 30,
  "autobot-plugins": 5,
};

async function scratch(name, body) {
  const dir = await mkdtemp(join(tmpdir(), "z-literal-"));
  const file = join(dir, name);
  await writeFile(file, body, "utf-8");
  return file;
}

const linesFlagged = async (name, body) => (await rule.check(await scratch(name, body))).map((d) => d.line);

describe("ds-z-index-literal (#19907)", () => {
  it("TRIPS on a number, a negative, a one-line rule, a token fallback and calc arithmetic", async () => {
    const found = await rule.check(
      await scratch(
        "a.vue",
        [
          ".a { z-index: 10; }",
          ".b {\n  z-index: -1;\n}",
          ".c { position: fixed; z-index:9999 !important }",
          ".d { z-index: var(--z-tooltip, 9999); }",
          ".e { z-index: calc(var(--z-modal) + 1); }",
        ].join("\n"),
      ),
    );
    expect(found.map((d) => d.line)).toEqual([1, 3, 5, 6, 7]);
    expect(found.every((d) => d.severity === "block")).toBe(true);
  });

  it("TRIPS on inline styles and on CSS written inside a script", async () => {
    const body = [
      '<div style="z-index: 5">',
      '<div :style="{ zIndex: 3 - index }">',
      "const a = { zIndex: '50' }",
      "const b = { 'z-index': 2 }",
      "el.style.zIndex = 1000",
      "el.style.setProperty('z-index', '7')",
      "el.style.cssText = `z-index: 10000;`",
    ].join("\n");
    expect(await linesFlagged("a.ts", body)).toEqual([1, 2, 3, 4, 5, 6, 7]);
  });

  it("TRIPS on Tailwind numbers and arbitrary values", async () => {
    const body = [
      '<div class="fixed z-50">',
      '<div class="hover:-z-10">',
      '<div class="z-[9999]">',
      "@apply relative z-10;",
    ].join("\n");
    expect(await linesFlagged("t.vue", body)).toEqual([1, 2, 3, 4]);
  });

  it("PASSES on tokens, keywords, computed names and look-alikes", async () => {
    const body = [
      ".a { z-index: var(--z-modal); }",
      ".b { z-index: var(--aui-z-raised) !important; }",
      ".c { z-index: auto; }",
      "  --z-10: 10;",
      ".d { max-z-index: 4; }",
      "/* z-index: 5 is documented here */",
      "/**\n * z-index: 6\n */",
      '<div style="z-index: var(--z-10)" class="p-4">',
      '<div class="z-(--z-50) z-[var(--z-dropdown)] z-dropdown z-auto">',
      "const a = { zIndex: 'var(--z-50)' }",
      "const b = { zIndex: stacked.length - index }",
      "interface P { zIndex?: number }",
      "const re = /[a-z-9]/",
    ].join("\n");
    expect(await linesFlagged("b.vue", body)).toEqual([]);
  });

  it("PASSES on a literal inside a trailing, block or HTML comment", async () => {
    const body = ["const a = 1 // z-index: 5", "/* was", "   z-index: 5", "*/", "<!-- was", "  z-index: 5", "-->"];
    expect(await linesFlagged("m.vue", body.join("\n"))).toEqual([]);
  });

  it("honours the line waiver", async () => {
    expect(await linesFlagged("c.vue", ".a { z-index: 3; } /* canonical: ignore ds-z-index-literal */")).toEqual([]);
  });

  it("is scoped to both apps, the kit and the plugins, tests left out", async () => {
    expect(ruleAppliesTo(rule, "autobot-frontend/src/views/A.vue")).toBe(true);
    expect(ruleAppliesTo(rule, "autobot-slm-frontend/src/assets/b.scss")).toBe(true);
    expect(ruleAppliesTo(rule, "libs/autobot-ui/src/components/C.vue")).toBe(true);
    expect(ruleAppliesTo(rule, "autobot-plugins/vnc/src/components/D.vue")).toBe(true);
    expect(ruleAppliesTo(rule, "autobot-frontend/src/utils/a.ts")).toBe(true);
    expect(ruleAppliesTo(rule, "docs/design/x.css")).toBe(false);
    expect(await linesFlagged("a.test.ts", "const a = { zIndex: 5 }")).toEqual([]);
  });

  it("the trees hold no literal z-index", async () => {
    const tracked = execSync(`git ls-files ${Object.keys(FLOORS).join(" ")}`, { cwd: repoRoot() })
      .toString()
      .trim()
      .split("\n")
      .filter((f) => ruleAppliesTo(rule, f));
    // Control: each tree was read, so "no findings" is not "read nothing".
    for (const [tree, floor] of Object.entries(FLOORS)) {
      expect(tracked.filter((f) => f.startsWith(`${tree}/`)).length, tree).toBeGreaterThan(floor);
    }
    const found = [];
    for (const f of tracked) found.push(...(await rule.check(join(repoRoot(), f))));
    expect(found.map((d) => `${d.file}:${d.line}`)).toEqual([]);
  });
});
