# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one detector for user-visible English literals in a `.vue` file (#15665, #12732).

Two guards read the same population: `slm_frontend_bare_ui_literals_test.py`
(#15665, the SLM console, zero baseline) and `hardcoded_ui_literal_ratchet_12732_test.py`
(#12732, both apps, per-file baseline). A second detector for the same question
is a fork, so the parser-based one #15665 wrote lives here and both import it.

WHAT COUNTS AS USER-VISIBLE, and the boundary is the whole design:

- a TEXT NODE inside a template, once tags, `{{ }}` interpolations and
  `{{ $t(...) }}` are removed. Each line of a multi-line text node is judged on
  its own;
- the value of an attribute a user reads -- `placeholder`, `title`, `alt`,
  `aria-label`, `aria-description`, `label`. A static `title="Delete node"` is
  as visible as body text and is the shape that hides from a text-node-only
  scan. Those six are a CLOSED list, not a rule: a literal in a custom
  component's own prop (`message`, `caption`, `hint`, `tooltip`) is user-visible
  and not seen (review finding on #17395);
- a string literal an INTERPOLATION shows (#17688): `{{ busy ? 'Saving' : 'Save' }}`,
  `{{ name || 'Unknown' }}`, `{{ 'By ' + name }}`, a template literal with its `${ }` holes. The
  places that count are in `_ui_literal_interpolation.py`; the text must be prose like a text node,
  and not a translation key (`cond ? 'area.save' : 'area.edit'` inside `t(...)`);
- (#12732 only) a SCRIPT literal: in `<script>`, a string literal in the
  position `.value = '...'`, `message: '...'`, `title: '...'`, `label: '...'`,
  `zeroText: '...'`, `nullText: '...'`, `confirm('...')`, `alert('...')` or `Error('...')`
  whose text has one of three shapes, the same three for every key:
  * prose: a capital followed by a lowercase letter, at least five characters
    (`Total Nodes`);
  * a byte size: a number and a byte unit, `0 B`, `0B`, `1.5 KB`, `2 GiB` (#19885);
  * an acronym plural: two or more capitals and an `s`, `SLOs`, `APIs` (#19885);
  * after `label:` only, a number with a time unit, `1h`, `24h`, `7d` (#20765).
  This is a regex over the script blocks; it has no second derivation (see the
  ratchet test). `label:`, `zeroText:` and `nullText:` and the two short shapes
  were added by #19885, whose sites (`zeroText: '0B'`, `nullText: '0 B'`,
  `label: 'SLOs'`) the prose rule alone could not see. Still not matched: a short
  word (`Chat`), a bare acronym (`PDF`), and a number with a time unit
  under any other key (`m.value = '3d'`, which is as often a mode identifier as visible text).
  `.ts` files are scanned only where `formatter_files()` in
  `_hardcoded_ui_literal_detect.py` says (`src/utils/format*.ts`, #19885), and
  only by the #12732 ratchet; every other `.ts` file is not scanned.

WHAT DOES NOT COUNT, listed because an unstated exclusion is how a guard ends up
measuring nothing:

- anything under 4 characters, or with no two consecutive letters: `OK`, `%`,
  `·`, `x`, `1.2` are not prose and flagging them teaches people to route
  around the gate;
- a bound attribute (`:title`, `v-bind:title`, `@`, `v-on:`) -- its value is an
  expression, and the expression may well be a `$t(...)` call;
- a script literal inside a `//` or `/* */` comment (#21038);
- `<script>`, `<style>`, `<code>`, `<pre>`, `<svg>` and `<path>` contents
  (a file or directory name inside `<code>` is not translatable prose);
- an interpolation itself, as opposed to a literal it shows, a `$t(...)`/`t(...)` call, a URL, a
  path, or a single CamelCase/snake_case identifier.

WHAT IS STILL NOT SEEN, so a pass is not a verdict on the whole file (#17688):

- a string literal inside a bound attribute (`:title="open ? 'Close' : 'Open'"`) or a directive
  (`v-text="'Hello'"`);
- a literal handed to a function in an interpolation (`{{ pad('Total') }}`), held in an array or an
  object there, or compared; nor what stands in the `${ }` of a template literal that is itself one of these;
- a whole lower-case word with a full stop (`'done.'`, `` `done.${n}` ``), which reads as the first part of a key;
- a literal with a comment between it and its operator (`busy ? /* now */ 'Saving' : ''`), and one that an arrow
  function with a block body returns (`() => { return 'Text' }`);
- an interpolation from a regular expression with a quote in it on (`s.replace(/'/g, '') || 'Fallback'`): the
  reader knows no regular expressions and takes the quote for the start of a literal;
- every attribute outside the six, every script position outside the list above, and `.ts` files
  other than the formatters;
- an interpolation with a tag-like `<` in it (`a <b`): the parser ends the text there. `a < b` is read.

The template is located after `<script>` and `<style>` blocks are blanked
(newlines kept, so line numbers hold). Otherwise a JSDoc example mentioning
`<template #x>` inside a script starts the greedy template match inside the
script (found by the second derivation, #12732).
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import NamedTuple

from repo_tests._ui_literal_interpolation import shown_literals

from tools.lint._comment_syntax import SCRIPT_ELEMENT, SCRIPT_ELEMENT_FLAGS, SCRIPT_OR_STYLE_ELEMENT, code_text

#: Attributes a user reads. `aria-*` included: a screen reader is a user.
_VISIBLE_ATTRS = frozenset({"placeholder", "title", "alt", "aria-label", "aria-description", "label"})

#: Elements whose contents are never prose.
_OPAQUE_TAGS = frozenset({"script", "style", "code", "pre", "svg", "path"})

#: Two consecutive LETTERS IN ANY SCRIPT, so `1.2`, `%` and `·` are not prose.
#:
#: `[A-Za-z]{2,}` until #17395: an ASCII-only word test in a guard whose entire
#: purpose is internationalisation. A hardcoded Arabic, Hebrew, Persian or Urdu
#: label contains no ASCII letter, so it scored as "not prose" and the guard
#: passed it -- four of the eleven shipped locales were invisible to the check
#: written to protect them. Measured when it was fixed: the widening surfaced
#: zero new offenders, so nothing had actually slipped through yet. The guard was
#: lucky rather than correct, which is precisely the state a guard must not be
#: left in.
#:
#: `[^\W\d_]` is "word character, not a digit, not an underscore" -- a letter in
#: any script.
_HAS_WORD = re.compile(r"[^\W\d_]{2,}", re.UNICODE)

#: Things that are not text even when they contain words.
_NOT_PROSE = re.compile(r"^(https?://|/|\.{1,2}/|#|\{|\$t\(|t\()")

#: A translation key, or its first or last part (`area.save`, `status.`, `.title`), which `t(...)` turns into text.
#: Matched against the text as written: ` files.` after a hole begins with a space and is prose.
_KEY = re.compile(r"^(?:\.?[\w-]+(?:\.[\w-]+)+\.?|\.[\w-]+|[a-z][\w-]*\.)\s*$")

_INTERPOLATION = re.compile(r"\{\{(.*?)\}\}", re.S)

_MIN_LENGTH = 4

#: "An identifier, not text": CamelCase with an interior capital (`FleetOverview`), or
#: snake/kebab with a separator (`node_id`, `kebab-case-thing`). A plain word such as
#: `Running` or `Close` is prose. The #15665 rule treated every single word as an
#: identifier, so it could not see a one-word label, the commonest literal there is.
#: Narrowing it (#12732) surfaced 181 main-GUI literals and one SLM one
#: (`OrchestrationView.vue`, "services", now a key).
_CODE_IDENTIFIER = re.compile(r"^([A-Za-z][a-z0-9]*[A-Z][A-Za-z0-9]*|[A-Za-z][A-Za-z0-9]*([_-][A-Za-z0-9]+)+)$")


# Closing tags tolerate whitespace and attributes (`</script >`), as browsers do (CodeQL py/bad-tag-filter).
_SCRIPT_BLOCK = re.compile(SCRIPT_OR_STYLE_ELEMENT, SCRIPT_ELEMENT_FLAGS)
#: The one SFC `<script>` body extractor, built from the shared element pattern; `_unconnected_frontend.py` reuses it.
SCRIPT_BODY = re.compile(SCRIPT_ELEMENT, SCRIPT_ELEMENT_FLAGS)
#: The closing quote is the opening one (backreference), so `alert("Can't connect")` is one
#: literal; the other two quote characters may occur inside it (#18802).
_SCRIPT_LITERAL = re.compile(
    r"""(?:\.value\s*=|message:|title:|label:|zeroText:|nullText:|confirm\(|alert\(|Error\()"""
    r"""\s*([`'"])((?:[A-Z][a-z](?:\\.|(?!\1).){3,}?)|\d+(?:\.\d+)?\s?[KMGTP]?i?B|[A-Z]{2,}s)\1"""
)
#: A number with a time unit, `1h`, `24h`, `7d`, `30 min` -- but only after `label:` (#20765). A general
#: unit shape would flag `viewMode === '3d'`; `label:` is the one key whose value is always shown. A
#: whole-tree measurement found these four sites and no other `label:` time value (0 false positives,
#: also for a quoted `'label'` key and a fractional `1.5h`).
_LABEL_TIME_LITERAL = re.compile(r"""(?<!\w)['"]?label['"]?\s*:\s*([`'"])(\d+(?:\.\d+)?\s?(?:ms|s|min|m|h|d|w))\1""")


def _script_texts(source: str) -> list[str]:
    """The text of every script-kind literal in a script body: the shared rule plus the label time unit.

    Comments are out first (#21038), by the shared stripper, which knows a string from a comment: a commented-out
    `label: '1h'` is not shown to anyone, and `'https://...'` stays whole.
    """
    source = code_text(source, name="script.ts", strip_trailing=True)
    return [m.group(2) for m in _SCRIPT_LITERAL.finditer(source)] + [
        m.group(2) for m in _LABEL_TIME_LITERAL.finditer(source)
    ]


KINDS = ("template-text", "attribute", "interpolation", "script")


class Hit(NamedTuple):
    """One literal: where, which kind, the full text, and the display label."""

    line: int
    kind: str
    text: str
    label: str


class _TemplateScan(HTMLParser):
    """Collects user-visible text nodes, attribute values and interpolated literals with line numbers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[Hit] = []
        self._opaque_depth = 0
        #: The text since the last tag or comment, and its first line: the parser hands `a < b` over in pieces.
        self._run: list[str] = []
        self._run_line = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # An opaque element's CONTENT is not prose, but attributes are read at
        # any depth: `<pre aria-label="Code block">`, or a `<code aria-label=...>`
        # nested in one, is announced to a screen reader.
        self.handle_startendtag(tag, attrs)
        if tag in _OPAQUE_TAGS:
            self._opaque_depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._end_run()
        for name, value in attrs:
            # A bound attribute's value is an expression, not a literal.
            if name.startswith((":", "v-bind:", "@", "v-on:")):
                continue
            if name in _VISIBLE_ATTRS and value and _is_prose(value):
                text = value.strip()
                self.found.append(Hit(self.getpos()[0], "attribute", text, f"{name}={text[:60]}"))

    def handle_endtag(self, tag: str) -> None:
        self._end_run()
        if tag in _OPAQUE_TAGS and self._opaque_depth:
            self._opaque_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._opaque_depth:
            return
        if not self._run:
            self._run_line = self.getpos()[0]
        self._run.append(data)

    def handle_comment(self, data: str) -> None:
        self._end_run()

    def close(self) -> None:
        super().close()
        self._end_run()

    def _end_run(self) -> None:
        text, self._run = "".join(self._run), []
        self._read_text(text)
        self._read_interpolations(text)

    def _read_text(self, text: str) -> None:
        # Drop every interpolation first: `{{ $t('x') }}` and `{{ count }}` are
        # not literals, and a line may mix one with real text. Blank it but keep its
        # newlines, so each line below still knows where it is.
        for offset, chunk in enumerate(_INTERPOLATION.sub(_blank, text).splitlines()):
            candidate = chunk.strip()
            if _is_prose(candidate):
                self.found.append(Hit(self._run_line + offset, "template-text", candidate, candidate[:60]))

    def _read_interpolations(self, text: str) -> None:
        """The literals each `{{ }}` puts on the screen (#17688)."""
        for match in _INTERPOLATION.finditer(text):
            for literal in shown_literals(match.group(1)):
                shown = literal.text.strip()
                if _is_prose(literal.prose) and not _KEY.match(literal.prose):
                    line = self._run_line + text.count("\n", 0, match.start(1) + literal.offset)
                    self.found.append(Hit(line, "interpolation", shown, shown[:60]))


def _is_prose(value: str) -> bool:
    text = value.strip()
    if len(text) < _MIN_LENGTH or not _HAS_WORD.search(text):
        return False
    if _NOT_PROSE.match(text) or _CODE_IDENTIFIER.match(text):
        return False
    return True


def _blank(match: re.Match[str]) -> str:
    """The block with every character but newlines replaced, so line numbers hold."""
    return re.sub(r"[^\n]", " ", match.group(0))


def _template_of(source: str) -> tuple[str, int] | None:
    """The `<template>` body and the line it starts on, or None."""
    cleaned = _SCRIPT_BLOCK.sub(_blank, source)
    match = re.search(r"<template[^>]*>(.*)</template>", cleaned, re.S)
    if not match:
        return None
    return match.group(1), cleaned[: match.start(1)].count("\n")


def template_hits(source: str) -> list[Hit]:
    """Every template-text, attribute and interpolation literal in one component, line-numbered."""
    template = _template_of(source)
    if template is None:
        return []
    body, offset = template
    scan = _TemplateScan()
    scan.feed(body)
    scan.close()
    return [hit._replace(line=hit.line + offset) for hit in scan.found]


def literals_in_source(source: str, label: str) -> list[str]:
    """Every user-visible bare literal in one component, as `label:line text`."""
    return [f"{label}:{hit.line} {hit.label}" for hit in template_hits(source)]


def script_literals(source: str) -> list[str]:
    """Every script-kind literal, from the `<script>` blocks only."""
    found: list[str] = []
    for block in SCRIPT_BODY.findall(source):
        found += _script_texts(block)
    return found


def ts_literals(source: str) -> list[tuple[str, str]]:
    """Every script-kind literal in a `.ts` module, read as one script body (#19885)."""
    return [("script", text) for text in _script_texts(source)]


def literals_in(source: str) -> list[tuple[str, str]]:
    """Every (kind, literal) of all four kinds in one `.vue` source."""
    return [(hit.kind, hit.text) for hit in template_hits(source)] + [
        ("script", text) for text in script_literals(source)
    ]
