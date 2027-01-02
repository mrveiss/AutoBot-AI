// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { collectTargetFiles, ruleAppliesTo, runRules } from "../registry.mjs";
import * as rule from "../rules/fe_table_lookup_fallback.mjs";

const count = (text) => rule.findHits(text).length;

describe("fe-table-lookup-fallback (#24005)", () => {
  it("TRIPS on a planted file (the control)", async () => {
    const dir = mkdtempSync(join(tmpdir(), "fe-table-lookup-"));
    const planted = join(dir, "Planted.ts");
    writeFileSync(planted, "const icons = { ok: 'check' }\nexport const icon = (s) => icons[s] ?? 'question'\n", "utf-8");
    const found = await rule.check(planted);
    rmSync(dir, { recursive: true });
    expect(found.map((d) => [d.line, d.severity])).toEqual([[2, "block"]]);
  });

  it.each([
    ["a typed table", "const m: Record<string, string> = {\n  a: 'b',\n}\nreturn m[status] || 'x'"],
    ["a table by its type alone", "function f(m: Record<string, string>, k) { return m[k] ?? '' }"],
    ["a prop", "defineProps<{ counts: Partial<Record<Kind, number>> }>()\ncounts[kind] ?? 0"],
    ["an index signature", "let m: { [k: string]: number }\nm[k] ?? 0"],
    ["a table of lists of lists", "const m: Record<string, Map<string, Array<string>>> = x\nm[k] ?? y"],
    ["a ref", "const m = ref<Record<string, string[]>>({})\nm.value[id] || []"],
    ["a computed table", "const m = computed(() => ({\n  a: t('a'),\n}))\nm.value[k] ?? k"],
    ["a table from another file, by its name", "ICONS[kind] ?? 'x'"],
    ["a table reduced from a list", "const ICONS = ['a', 'b'].reduce((t, k) => ({ ...t, [k]: k }), {})\nICONS[kind] ?? 'x'"],
    ["a table reduced behind a comment", "const ICONS = ['a'] /* labels */ .reduce(build, {})\nICONS[kind] ?? 'x'"],
    ["the operator on the next line", "const m = { a: 1 }\nm[k]\n  ?? 0"],
    ["a key with a call or an index", "const m = { a: 1 }\nm[k.toLowerCase()] ?? 0\nm[ks[0]] ?? 0", 2],
    ["a lookup behind a comment", "const m = { a: 1 }\n/* the icon */ m[k] ?? 0"],
    ["a cast", "const m = { a: 1 }\n(m as Record<string, number>)[k] ?? 0"],
    ["the assigning form", "const m: Record<string, string[]> = {}\nm[k] ??= []"],
    ["a template", "const V = { a: 'b' }\n<Icon :name=\"V[status] ?? 'x'\" />"],
  ])("TRIPS on %s", (_name, text, hits = 1) => {
    expect(count(text)).toBe(hits);
  });

  it.each([
    ["the helper", "const m = { a: 1 }\nownValue(m, k, 0)"],
    ["an array", "const list = [1, 2]\nlist[i] ?? 0"],
    ["a list with an upper-case name", "const ROWS: readonly Row[] = [first]\nROWS[i] ?? 0"],
    ["a nested list over several lines", "const ROWS = Object.freeze([\n  ['a]', b[0]], // ]\n])\nROWS[row] ?? null"],
    ["a list from a computed body", "const rows = computed(() => {\n  return items.value\n})\nrows.value[i] ?? null"],
    ["a list of records", "const rows: Record<string, unknown>[] = []\nrows[i] ?? null"],
    ["a list of nested records", "const rows = ref<Record<string, Array<string>>[]>([])\nrows.value[i] ?? null"],
    ["a fixed key", "const m = { a: 1 }\nm['a'] ?? 0\nICONS[0] ?? ''\nROWS[ROWS.length - 1] ?? ''"],
    ["a lookup without a fallback", "const m = { a: 1 }\nm[k]"],
    ["a comment", "const m = { a: 1 }\n// was m[k] ?? 0"],
    ["a waived line", "const m = { a: 1 }\nm[k] ?? 0 // canonical: ignore fe-table-lookup-fallback (a Map-like proxy)"],
  ])("PASSES on %s", (_name, text) => {
    expect(count(text)).toBe(0);
  });

  it("covers both apps and the kit, and leaves tests out", async () => {
    for (const file of ["autobot-frontend/src/components/X.vue", "autobot-slm-frontend/src/X.vue", "libs/autobot-ui/src/x.ts"]) {
      expect(ruleAppliesTo(rule, file)).toBe(true);
    }
    expect(await rule.check("autobot-frontend/src/utils/x.test.ts")).toEqual([]);
  });
});

describe("the whole tree (#24005)", () => {
  it("is clean, with no list of exceptions", async () => {
    const files = await collectTargetFiles([rule]);
    expect(files.length).toBeGreaterThan(1000);
    expect(await runRules([rule], files)).toEqual([]);
  });
});
