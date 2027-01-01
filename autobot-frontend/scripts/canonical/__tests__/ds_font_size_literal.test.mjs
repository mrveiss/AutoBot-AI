// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { execSync } from "node:child_process";
import { mkdtemp, mkdir, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { repoRoot, ruleAppliesTo } from "../registry.mjs";
import * as rule from "../rules/ds_font_size_literal.mjs";

//: Reach floors per tree: a sweep that read fewer files than this proves nothing about that tree.
const FLOORS = {
  "autobot-frontend/src": 500,
  "autobot-slm-frontend/src": 50,
  "libs/autobot-ui/src": 30,
  "autobot-plugins": 5,
};

async function scratch(name, body) {
  const dir = await mkdtemp(join(tmpdir(), "fs-literal-"));
  const file = join(dir, name);
  await writeFile(file, body, "utf-8");
  return file;
}

const linesFlagged = async (name, body) => (await rule.check(await scratch(name, body))).map((d) => d.line);

describe("ds-font-size-literal (#19907)", () => {
  it("TRIPS on rem, px, pt, a one-line rule, a token fallback and calc arithmetic", async () => {
    const found = await rule.check(
      await scratch(
        "a.scss",
        [
          ".a { font-size: 0.875rem; }",
          ".b {\n  font-size: 13px;\n}",
          ".c { color: red; font-size:12pt !important }",
          ".d { font-size: var(--text-sm, 0.875rem); }",
          ".e { font-size: calc(var(--text-sm) + 2px); }",
        ].join("\n"),
      ),
    );
    expect(found.map((d) => d.line)).toEqual([1, 3, 5, 6, 7]);
    expect(found.every((d) => d.severity === "block")).toBe(true);
  });

  it("TRIPS on the shorthand, inline styles, script options, SVG attributes and Tailwind", async () => {
    const body = [
      ".a { font: 600 13px/1.4 sans-serif; }",
      "ctx.font = '12px monospace'",
      "const a = { font: '11px sans-serif' }",
      '<p style="font-size: 14px">',
      "const b = { fontSize: '12px' }",
      "const c = { fontSize: 14 }",
      "const d = { 'font-size': '.7rem' }",
      '<text font-size="10">',
      '<span class="text-[13px]">',
    ].join("\n");
    expect(await linesFlagged("a.vue", body)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9]);
  });

  it("PASSES on tokens, relative units, keywords, computed names and look-alikes", async () => {
    const body = [
      ".a { font-size: var(--text-sm); }",
      ".b { font-size: var(--aui-text-xs) !important; }",
      ".c { font-size: inherit; font: inherit; }",
      ".d { font-size: 0.85em; }",
      ".e { font-size: 90%; }",
      ".f { font-size: calc(var(--aui-avatar-size) * 0.375); }",
      "  --font-size-xs: 0.75rem;",
      "  --btn-font-size: 14px;",
      ".g { line-height: 1.5; font: var(--text-sm)/1.5 sans-serif; }",
      "/* font-size: 13px is documented here */",
      " * font-size: 14px",
      "const a = { fontSize: '0.9em' }",
      "const b = { fontSize: props.size }",
      "interface P { fontSize?: number }",
      '<span class="text-[#fff] text-[var(--text-xs)] text-sm">',
    ].join("\n");
    expect(await linesFlagged("b.vue", body)).toEqual([]);
  });

  it("honours the line waiver", async () => {
    expect(await linesFlagged("c.vue", ".a { font-size: 13px; } /* canonical: ignore ds-font-size-literal */")).toEqual(
      [],
    );
  });

  it("holds a recorded file to its recorded count, in both directions", async () => {
    const dir = await mkdtemp(join(tmpdir(), "fs-waiver-"));
    const [rel, count] = [...rule.waivedFilesForTest()].find(([, n]) => n > 1);
    await mkdir(join(dir, rel, ".."), { recursive: true });
    const file = join(dir, rel);
    const body = (n) => Array.from({ length: n }, () => ".a { font-size: 13px; }").join("\n");
    await writeFile(file, body(count), "utf-8");
    expect(await rule.check(file)).toEqual([]);
    await writeFile(file, body(count + 1), "utf-8");
    expect((await rule.check(file)).map((d) => d.line)).toEqual([count + 1]);
    await writeFile(file, body(count - 1), "utf-8");
    expect((await rule.check(file)).map((d) => d.message)).toEqual([expect.stringContaining("lower the entry")]);
  });

  it("is scoped to both apps, the kit and the plugins, tests left out", async () => {
    expect(ruleAppliesTo(rule, "autobot-frontend/src/views/A.vue")).toBe(true);
    expect(ruleAppliesTo(rule, "autobot-slm-frontend/src/assets/b.scss")).toBe(true);
    expect(ruleAppliesTo(rule, "libs/autobot-ui/src/components/C.vue")).toBe(true);
    expect(ruleAppliesTo(rule, "autobot-plugins/terminal/src/components/D.vue")).toBe(true);
    expect(ruleAppliesTo(rule, "autobot-frontend/src/utils/a.ts")).toBe(true);
    expect(ruleAppliesTo(rule, "docs/design/x.css")).toBe(false);
    expect(await linesFlagged("a.spec.ts", "const a = { fontSize: 14 }")).toEqual([]);
  });

  it("the trees hold exactly what the baseline records", async () => {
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
    expect(found.map((d) => `${d.file}:${d.line} ${d.message}`)).toEqual([]);
    // Control: every entry names a file the sweep read, with a count above zero.
    const read = new Set(tracked);
    for (const [file, count] of rule.waivedFilesForTest()) {
      expect(read.has(file), file).toBe(true);
      expect(count, file).toBeGreaterThan(0);
    }
  });
});
