// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { basename, dirname, join, resolve } from "node:path";

import { makeDiagnostic } from "../diagnostic.mjs";
import { repoRoot } from "../registry.mjs";

export const RULE_ID = "ds-analysis-panel-unstyled";
export const ISSUE = "#24015";
//: `block`: the stylesheet is loaded `scoped`, so a panel that only borrows its class names gets a bare
//: browser button and an unstyled card, and nothing else says so.
export const SEVERITY = "block";
export const TARGETS = ["autobot-frontend/src/components/analytics"];
export const EXTENSIONS = [".vue"];
export const DESCRIPTION =
  "a code analysis panel that uses a class of analysis-panel-shared.css without loading that file or styling the class itself";
export const SHARED_STYLESHEET = "autobot-frontend/src/components/analytics/styles/analysis-panel-shared.css";
export const FIX_HINT = `Add \`<style scoped src="@/components/analytics/styles/${basename(SHARED_STYLESHEET)}"></style>\` to the component`;

const COMMENT = /\/\*[\s\S]*?\*\//g;
//: Every class in a selector: `.summary-card`, and both of `.plain-section .section-content`.
const ANY_CLASS = /\.([a-zA-Z][\w-]*)(?=[^;{}]*\{)/g;
//: `.item-severity` of `.item-severity.high`: the class a rule starts from, not a state or a part of it.
const LEADING_CLASS = /(?:^|[{},])\s*\.([a-zA-Z][\w-]*)(?=[^;{}]*\{)/g;
const STYLE_BLOCK = /<style\b([^>]*)>([\s\S]*?)<\/style>/g;
const CLASS_ATTRIBUTE = /(?<![\w-])(:|v-bind:)?class=(?:"([^"]*)"|'([^']*)')/g;

/** `sfc` with its HTML comments blanked out, so that every offset stays. */
const withoutComments = (sfc) => sfc.replace(/<!--[\s\S]*?-->/g, (m) => " ".repeat(m.length));

const classes = (css, pattern) => new Set([...css.replace(COMMENT, "").matchAll(pattern)].map((m) => m[1]));

/**
 * Every class that a selector of `css` names. Not checked: whether that selector reaches the element. A panel
 * with `.x .summary-card` passes for a `.summary-card` that stands outside `.x`.
 */
export const namedClasses = (css) => classes(css, ANY_CLASS);
/** The classes that a selector of `css` starts from. */
export const leadingClasses = (css) => classes(css, LEADING_CLASS);

/** The class names in a bound value: quoted ones and the keys of an object, not a string something is compared with. */
function boundNames(value) {
  const plain = value.replace(/[=!]==?\s*'[^']*'/g, "");
  return [...plain.matchAll(/'([^']*)'|(?<=[{,]\s*)([a-zA-Z_]\w*)(?=\s*[:,}])/g)].flatMap((m) => (m[1] ?? m[2]).split(/\s+/));
}

/** `[class, offset]` for every class named in the template. Not seen: one put together in a template string or in script. */
export function usedClasses(sfc) {
  const template = withoutComments(sfc.slice(0, sfc.lastIndexOf("</template>")));
  return [...template.matchAll(CLASS_ATTRIBUTE)].flatMap((match) => {
    const [, bound, double, single] = match;
    const value = double ?? single;
    const names = bound ? boundNames(value.replaceAll('"', "'")) : value.split(/\s+/);
    return names.filter(Boolean).map((name) => [name, match.index]);
  });
}

/** Everything the component styles: its own blocks, and the files they name. */
function loadedCss(filePath, sfc) {
  return [...withoutComments(sfc).matchAll(STYLE_BLOCK)]
    .map(([, attributes, body]) => {
      const src = attributes.match(/\bsrc="([^"]+)"/)?.[1];
      if (!src) return body;
      const file = src.startsWith("@/") ? join(repoRoot(), "autobot-frontend/src", src.slice(2)) : resolve(dirname(filePath), src);
      return readFileSync(file, "utf-8");
    })
    .join("\n");
}

let sharedOnce;
function sharedClasses() {
  sharedOnce ??= leadingClasses(readFileSync(join(repoRoot(), SHARED_STYLESHEET), "utf-8"));
  // An empty list would pass every panel.
  if (sharedOnce.size === 0) throw new Error(`${RULE_ID}: ${SHARED_STYLESHEET} styles no class`);
  return sharedOnce;
}

export async function check(filePath) {
  const sfc = await readFile(filePath, "utf-8");
  const own = namedClasses(loadedCss(filePath, sfc));
  const shared = sharedClasses();
  return usedClasses(sfc)
    .filter(([name]) => shared.has(name) && !own.has(name))
    .map(([name, offset]) => {
      const line = sfc.slice(0, offset).split("\n").length;
      return makeDiagnostic({
        ruleId: RULE_ID,
        issue: ISSUE,
        severity: SEVERITY,
        file: filePath,
        line,
        col: 0,
        message: `\`.${name}\` has no rule here: the shared stylesheet that styles it is not loaded`,
        snippet: sfc.split("\n")[line - 1].trim().slice(0, 120),
        fixHint: FIX_HINT,
      });
    });
}
