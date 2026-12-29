// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";

import { findOutsideComments, withoutComments } from "../kit.mjs";

const COLOUR = /color\s*:\s*red/g;
const WAIVER = /canonical:\s*ignore/;
const found = (text) => findOutsideComments(text, [COLOUR], WAIVER).map(({ idx, col }) => [idx + 1, col]);

describe("findOutsideComments (#24016)", () => {
  it.each([
    ["on one line", ".a { color: red; }", [[1, 5]]],
    ["over two lines, at the line it begins on", ".a {\n  color:\n    red;\n}", [[2, 2]]],
    ["behind a comment", "  /* was blue */ color: red;", [[1, 17]]],
    ["in a rule for every element", "* { color: red; }", [[1, 4]]],
    ["after a path with a star", "get('/api/*');\ncolor: red; /* end */", [[2, 0]]],
    ["after a web address", "a = 'https://x'; color: red", [[1, 17]]],
    ["after a comment at the end of a line that names a path", "x = 1 // under /*\ncolor: red\n/* end */", [[2, 0]]],
    ["after a string that holds the start of a comment", "a = ' /* ', b = '<!--'; color: red /* end */ // -->", [[1, 24]]],
    ["twice on a line", "color: red; color: red", [[1, 0], [1, 12]]],
  ])("finds a declaration %s", (_name, text, places) => {
    expect(found(text)).toEqual(places);
  });

  it.each([
    ["a comment", "/* color: red */"],
    ["a comment over several lines", "/**\n * color: red\n */"],
    ["a comment in a template", "<!--\n  color: red\n-->"],
    ["a line that is a comment", "  // color: red"],
    ["a comment behind an equals sign", "x = /* color: red */ 1"],
    ["a comment that quotes a word", "/* don't\n color: red */"],
    ["a line with the waiver", "color: red; /* canonical: ignore */"],
    ["a value with the waiver on its own line", "color:\n  red; /* canonical: ignore */"],
  ])("leaves out %s", (_name, text) => {
    expect(found(text)).toEqual([]);
  });

  it("keeps every other character at its place", () => {
    const text = "a /* b\r\nc */ d\n<!-- e -->f";
    const code = withoutComments(text);
    expect(code).toHaveLength(text.length);
    expect(code.split("\n").map((line) => line.trim())).toEqual(["a", "d", "f"]);
  });
});
