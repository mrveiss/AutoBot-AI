# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The executable lines of a file, with its prose removed (#17941).

A guard that greps a file for a literal is satisfied when that literal appears
in the file's **own comment** -- so deleting the real thing leaves the guard
green. The comment explaining why a flag matters sits one line above the flag,
which is exactly the distance a whole-file substring check cannot see. Python
can retreat to an AST; shell, YAML and git hooks cannot, and those are written
to be self-documenting, so the hazard is worst exactly where the fallback is
missing.

Seven guards had each written their own stripper before this module existed,
with different blind spots and two different signatures. That duplication was
the enabler: a new text-keyed guard either rediscovered the problem,
re-implemented the fix, or forgot -- and forgetting is silent, because the
guard passes. One implementation, tested once, is the fix.

## What this does that the private copies did not

Every private copy dropped **whole-line** comments only, and
`git_repo_root_calls_are_guarded_17418_test` stated the reason honestly: a `#`
inside a string is not a comment, and a regex that ignores that reintroduces
the same class one level down. That reasoning was right, and it is why this
module scans character by character tracking quote state instead of using a
regex. A trailing comment is now stripped correctly, including the cases the
regex approach would have broken:

    echo "a # b"        # the inner # is data, the outer one is a comment
    grep '#!/bin/sh' f  # the # inside single quotes is data
    echo \\# literal     # an escaped # in shell is data

## What it deliberately does not do

Heredoc bodies are not parsed. Text inside `<<EOF ... EOF` is data, not code,
but tracking heredoc state needs a shell parser and the wrong answer there is
the permissive one. `strip_trailing=` therefore defaults to **False** for the
line-oriented API, so a caller opts in to the cleverness and the conservative
behaviour matches what the seven call sites already relied on.
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_left
from pathlib import Path
from typing import Iterable, Iterator, NamedTuple, Sequence

# Run as a bare script by pre-commit and CI, where the repo root is not on sys.path; the lexer lives in autobot_shared.
if str(Path(__file__).resolve().parents[2]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from autobot_shared.html_comments import HTML_COMMENT_PATTERN  # noqa: E402
from autobot_shared.js_lexer import (  # noqa: E402
    BLOCK_COMMENT,
    LINE_COMMENT,
    blank_block_comment,
    is_closed_block_comment,
    lex_js,
)

#: Comment markers by file suffix. Selected by file type rather than assumed,
#: because the whole point is that the caller's file may not be Python.
_MARKERS: dict[str, tuple[str, ...]] = {
    ".py": ("#",),
    ".sh": ("#",),
    ".bash": ("#",),
    ".yml": ("#",),
    ".yaml": ("#",),
    ".toml": ("#",),
    ".cfg": ("#",),
    ".ini": ("#",),
    ".ts": ("//",),
    ".mts": ("//",),
    ".cts": ("//",),
    ".js": ("//",),
    ".mjs": ("//",),
    ".cjs": ("//",),
    ".vue": ("//",),
    ".json5": ("//",),
    # Markdown has no comment syntax: a leading `#` is a heading, which is
    # content a reader sees. Chosen by the processor, not defaulted (#17941).
    ".md": (),
}

#: Files with no suffix -- git hooks, `install.sh`-style scripts invoked by
#: name. Hash is the only sane default and is what every such file here uses.
_DEFAULT_MARKERS: tuple[str, ...] = ("#",)

#: A Jinja template: `{# ... #}` comments are removed on top of the host format's line marker (#22099).
JINJA_SUFFIX = ".j2"

#: Suffixes whose quoting rules include a backslash escape outside quotes.
#: In shell `echo \# x` prints a literal `#`; in Python it does not.
_BACKSLASH_ESCAPES = frozenset({".sh", ".bash", ""})

#: Suffixes with C-style block comments. `slm_frontend_i18n_parity_test` had to
#: handle these and did it by anchoring `/*` to a line start or whitespace,
#: because `import.meta.glob('../locales/*.json')` contains `/*` and an
#: unanchored pattern ate the rest of the file up to the next `*/` -- failing on
#: the very line it guards. The anchor was a heuristic; quote tracking is the
#: actual answer, since a `/*` inside a string literal is data in every case the
#: heuristic was approximating.
BLOCK_COMMENT_SUFFIXES = frozenset({".ts", ".mts", ".cts", ".js", ".mjs", ".cjs", ".vue", ".json5"})


class CodeLine(NamedTuple):
    """One executable line: its 1-based number and its text."""

    lineno: int
    text: str


def markers_for(name: str | Path) -> tuple[str, ...]:
    """Comment markers for a file, chosen by suffix."""
    return _MARKERS.get(Path(name).suffix, _DEFAULT_MARKERS)


def strip_trailing_comment(line: str, markers: Sequence[str], *, escapes: bool = False) -> str:
    """*line* with any trailing comment removed, respecting quotes.

    Scans character by character rather than matching a pattern, because the
    only way to know whether a `#` opens a comment is to know whether it is
    inside a quoted run. `escapes` enables shell's backslash, where `\\#` is a
    literal and does not start a comment.
    """
    quote: str | None = None
    i = 0
    while i < len(line):
        char = line[i]
        if escapes and char == "\\" and quote != "'":
            i += 2  # the next character is data whatever it is
            continue
        if quote is not None:
            if char == quote:
                quote = None
            i += 1
            continue
        if char in ("'", '"'):
            quote = char
            i += 1
            continue
        for marker in markers:
            if line.startswith(marker, i):
                return line[:i]
        i += 1
    return line


class _BlockScan:
    """One `strip_block_comments` pass, read off the shared JS-family lexer (``autobot_shared.js_lexer``, #22194).

    The lexer decides strings, template nesting, regex literals and comments; this keeps its own output contract:
    each `/* */` comment becomes the blanks of its body (newlines kept), a `//` comment stays and its output offset is
    recorded in ``cuts``, and ``unterminated`` names what the text ended inside.
    """

    def __init__(self, text: str, line_comments: bool) -> None:
        self.text = text
        self.line_comments = line_comments
        self.cuts: list[int] = []  # output offsets where a `//` comment starts: the one source for "where it begins"
        self.unterminated: str | None = None  # ``"block comment"`` or ``"quote"`` once run() ended inside one

    def run(self) -> str:
        lexed = lex_js(self.text, line_comments=self.line_comments)
        self.unterminated = lexed.unterminated
        out: list[str] = []
        size = 0
        for kind, piece in lexed.pieces:
            if kind == BLOCK_COMMENT:
                piece = blank_block_comment(piece)
            elif kind == LINE_COMMENT:
                self.cuts.append(size)
            out.append(piece)
            size += len(piece)
        return "".join(out)


def strip_block_comments(text: str, *, line_comments: bool = False) -> str:
    """*text* with `/* ... */` runs removed, respecting string literals.

    Quote-aware for the reason above: the construct that broke the heuristic
    was a glob pattern inside quotes, and tracking quotes answers that exactly
    rather than approximately. Newlines inside a removed run are preserved, so
    line numbers downstream still refer to the original file.

    `line_comments` makes the scan step over a `//` comment (outside a string)
    to the end of the line, keeping its text. Without it an apostrophe or `/*`
    in prose after `//` is read as code -- a `worker's` opens a "string" that
    swallows every later `/**/` glob in the file (#21509). Opt-in because CSS,
    the other direct caller, has no `//` comments.
    """
    return _BlockScan(text, line_comments).run()


#: The one ``<script>`` element pattern, its body in the one group; compile it with ``SCRIPT_ELEMENT_FLAGS``. The
#: closing tag tolerates whitespace and attributes (``</script >``), as browsers do. ``repo_tests`` builds its SFC
#: script extractor (``_ui_literal_scan.SCRIPT_BODY``) from it.
SCRIPT_ELEMENT = r"<script(?=[\s>/])[^>]*>(.*?)</script(?=[\s>/])[^>]*>"
SCRIPT_ELEMENT_FLAGS = re.DOTALL | re.IGNORECASE

#: The one ``<script>`` or ``<style>`` element pattern, same boundary as ``SCRIPT_ELEMENT``: the tag name is anchored
#: with a lookahead, since ``\b`` also matches ``-`` and ``<script-runner>`` would open a block (#21797). Named groups
#: (``elem_tag``, ``elem_body``) so it embeds in a larger pattern without renumbering it. ``_SFC_MARKUP`` and
#: ``repo_tests._ui_literal_scan._SCRIPT_BLOCK`` are both built from it.
SCRIPT_OR_STYLE_ELEMENT = (
    r"<(?P<elem_tag>script|style)(?=[\s>/])[^>]*>(?P<elem_body>.*?)</(?P=elem_tag)(?=[\s>/])[^>]*>"
)

#: The top level of a `.vue` component, read left to right so that what sits inside a block is never taken for a block
#: of its own. A root ``<script>``/``<style>`` element is consumed whole (``code``): a ``<template>`` or ``<!--`` at a
#: line start inside a template literal in script is script text. Markup is the root ``<template>`` body (``one``
#: when it closes on its opening line, else ``body`` up to the LAST ``</template>`` before the next root
#: ``<script>``/``<style>`` or the end of the file, wherever it is indented, so a slot's ``<template #x>`` never
#: closes it) or an HTML comment opened at a line start, the licence header above it.
_SFC_MARKUP = re.compile(
    rf"(?P<code>^{SCRIPT_OR_STYLE_ELEMENT})"
    r"|^<template(?=[\s>/])[^>]*>(?:(?P<one>[^\n]*?)</template\s*>[ \t]*$"
    r"|(?P<body>(?:(?!^<(?:script|style)(?=[\s>/])).)*)</template\s*>)"
    rf"|(?P<comment>^{HTML_COMMENT_PATTERN})",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)


class _FileScan(NamedTuple):
    """One file's pass: its text with block comments blanked, the `//` comment offsets, what it ended inside."""

    text: str
    cuts: list[int]
    unterminated: str | None


def _scan_chunk(text: str, line_comments: bool) -> _FileScan:
    """One ``_BlockScan`` run over *text*: the blanked text, its `//` offsets and what it ended inside."""
    scan = _BlockScan(text, line_comments)
    out = scan.run()
    return _FileScan(out, scan.cuts, scan.unterminated)


def _markup_spans(text: str) -> list[tuple[int, int]]:
    """The ``(start, end)`` of each markup span of a `.vue` text (see ``_SFC_MARKUP``): a template's body, a comment."""
    spans = []
    for found in _SFC_MARKUP.finditer(text):
        group = next((g for g in ("one", "body", "comment") if found.group(g) is not None), None)
        if group:  # a script or style block is code: no span
            spans.append(found.span(group))
    return spans


def _region_bounds(text: str) -> list[tuple[int, int, bool | None]]:
    """The `.vue` regions scanned apart, in order: ``None`` is markup (kept verbatim), ``False`` a root ``<style>``
    element, read for block comments only because CSS has no `//` comment (#22557)."""
    bounds: list[tuple[int, int, bool | None]] = [(*span, None) for span in _markup_spans(text)]
    for found in _SFC_MARKUP.finditer(text):
        if found.group("code") is not None and (found.group("elem_tag") or "").lower() == "style":
            bounds.append((*found.span("code"), False))
    return sorted(bounds)


class _ScanAcc:
    """The pieces of one `.vue` file's scan: output text, `//` cut offsets (in output coordinates), what it ended in."""

    def __init__(self) -> None:
        self.out: list[str] = []
        self.cuts: list[int] = []
        self.size = 0
        self.ended: str | None = None

    def keep(self, chunk: str) -> None:
        self.out.append(chunk)
        self.size += len(chunk)

    def scan(self, chunk: str, line_comments: bool) -> None:
        scanned = _scan_chunk(chunk, line_comments)
        self.cuts.extend(self.size + cut for cut in scanned.cuts)
        self.keep(scanned.text)
        self.ended = self.ended or scanned.unterminated


def _scan_regions(text: str) -> _FileScan:
    """A `.vue` component scanned per region (#21571): markup kept as it is, the rest read as code.

    The template, and the HTML comment above it, have no `/* */` and no `//` comments: a path such as
    ``/api/errors/*`` in their prose opened a block that blanked every line to the next ``*/`` or to the end of the
    file, and an apostrophe in prose opened a string that kept a later real comment as code. ``<!-- -->`` comments
    are left in the text on purpose -- ``strip_html_comments`` is the explicit call for a guard that wants them
    gone, and removing them here would move the count of every guard that reads a commented-out element. The pass
    does not carry its state across a markup span. A `/** */` header outside both is still read as the comment it is,
    and text with no markup span (a snippet of script) is scanned whole. A root ``<style>`` element has no `//`
    comment, so ``url(//cdn/x)`` there is data (#22557).
    """
    acc, last = _ScanAcc(), 0
    for start, end, line_comments in [*_region_bounds(text), (len(text), len(text), None)]:
        acc.scan(text[last:start], True)
        if line_comments is None:
            acc.keep(text[start:end])
        else:
            acc.scan(text[start:end], line_comments)
        last = end
    return _FileScan("".join(acc.out), acc.cuts, acc.ended)


def _scan_file(text: str, suffix: str) -> _FileScan | None:
    """The block-comment pass over *text*; ``None`` for a suffix with no block comments."""
    if suffix not in BLOCK_COMMENT_SUFFIXES:
        return None
    if suffix == ".vue":
        return _scan_regions(text)
    return _scan_chunk(text, True)


#: Jinja's delimiters: a comment, and the two constructs whose body is Jinja code (strings live only there).
_JINJA_COMMENT = ("{#", "#}")
_JINJA_CODE = {"{{": "}}", "{%": "%}"}


def _jinja_code_end(text: str, i: int, close: str) -> int:
    """The offset just past the *close* of the Jinja expression whose body starts at *i*; quoted text is skipped."""
    quote = None
    while i < len(text):
        char = text[i]
        if quote is not None and char == "\\":
            i += 1  # the escaped character is data
        elif quote is not None:
            quote = None if char == quote else quote
        elif char in ("'", '"'):
            quote = char
        elif text.startswith(close, i):
            return i + len(close)
        i += 1
    return len(text)


def blank_jinja_comments(text: str) -> str:
    """*text* with each Jinja `{# ... #}` comment (single- or multi-line) blanked, newlines kept (#22099).

    Text outside `{{ }}` / `{% %}` has no quotes in Jinja, so a `{#` there opens a comment whatever surrounds it; in
    an expression a quoted `"{#"` is a string and is data. An unclosed `{#` blanks to the end of the text.
    """
    out: list[str] = []
    i = 0
    while i < len(text):
        opener = next((o for o in (*_JINJA_CODE, _JINJA_COMMENT[0]) if text.startswith(o, i)), None)
        if opener is None:
            out.append(text[i])
            i += 1
            continue
        if opener in _JINJA_CODE:
            end = _jinja_code_end(text, i + 2, _JINJA_CODE[opener])
            out.append(text[i:end])
        else:
            found = text.find(_JINJA_COMMENT[1], i + 2)
            end = len(text) if found < 0 else found + 2
            out.append(_blank(text[i:end]))
        i = end
    return "".join(out)


def _scan_block_syntax(text: str, suffix: str) -> tuple[str, list[int] | None]:
    """*text* with block comments blanked, and the offsets where `//` comments start; `None` for other syntaxes."""
    if suffix == JINJA_SUFFIX:
        return blank_jinja_comments(text), None
    scanned = _scan_file(text, suffix)
    return (text, None) if scanned is None else (scanned.text, scanned.cuts)


def unterminated_construct(source: str | Path, *, name: str | Path | None = None) -> str | None:
    """What the block-comment pass of *source* ended inside, or ``None`` when it ended in code (#21571).

    ``"block comment"`` or ``"quote"``: the rest of the file was read as that and every guard going through
    `code_lines` is blind to it. A suffix with no block comments is never unterminated. `code_lines` itself does not
    raise on this -- about a hundred guards read through it -- so a file that does it is reported here.
    ``repo_tests/no_unterminated_construct_21571_test.py`` runs it over every tracked source file.
    """
    text, name = _read(source, name)
    scanned = _scan_file(text, Path(name).suffix if name is not None else "")
    return None if scanned is None else scanned.unterminated


def _cut_comment(raw: str, start: int, cuts: list[int]) -> str:
    """*raw* (the line that begins at output offset *start*) up to the `//` comment the scanner found in it.

    The scanner has already walked strings, templates, regex literals and block comments, so its offsets are the
    only answer to "where does a trailing comment begin" on this path; a quote-only re-scan of the line would
    disagree on a `//` inside a regex class.
    """
    index = bisect_left(cuts, start)
    if index < len(cuts) and cuts[index] < start + len(raw):
        return raw[: cuts[index] - start]
    return raw


def code_lines(
    source: str | Path,
    *,
    name: str | Path | None = None,
    strip_trailing: bool = False,
    join_continuations: bool = False,
) -> list[CodeLine]:
    """The lines of *source* that are not comments.

    *source* is the text, or a `Path` to read. `name` selects the comment
    syntax when the text is passed directly; with a `Path` the path supplies it.

    `join_continuations` folds backslash-continued lines into one entry,
    reported at the line number where the command **starts**. A guard that asks
    "does this command swallow its exit code" has to read the command, not the
    first physical line of it -- the redirect and the `|| true` can sit two
    lines below the thing the guard matched on.
    """
    text, name = _read(source, name)
    markers = markers_for(name) if name is not None else _DEFAULT_MARKERS
    suffix = Path(name).suffix if name is not None else ""
    text, cuts = _scan_block_syntax(text, suffix)
    trailing = (cuts, markers, suffix in _BACKSLASH_ESCAPES) if strip_trailing else None
    kept = _code_lines_of(text, markers, trailing, cuts)
    return _join_continuations(kept) if join_continuations else kept


def _read(source: str | Path, name: str | Path | None) -> tuple[str, str | Path | None]:
    """``(text, name)`` of *source*: a `Path` is read and names itself, a string is the text."""
    if isinstance(source, Path):
        return source.read_text(encoding="utf-8"), name or source
    return source, name


def _starts_comment(raw: str, start: int, markers: Sequence[str], cuts: list[int] | None) -> bool:
    """Whether the line *raw*, beginning at output offset *start*, is a whole-line comment.

    On the block-comment suffixes the scanner's own `//` offsets decide, so a line inside a template literal or
    string that merely begins with `//` is code; elsewhere the marker prefix does.
    """
    indent = len(raw) - len(raw.lstrip())
    if cuts is not None:
        index = bisect_left(cuts, start + indent)
        return index < len(cuts) and cuts[index] == start + indent
    return any(raw[indent:].startswith(marker) for marker in markers)


def _code_lines_of(
    text: str, markers: Sequence[str], trailing: tuple | None, cuts: list[int] | None = None
) -> list[CodeLine]:
    """The lines of *text* that are not whole-line comments, each cut at its trailing comment if *trailing*.

    *cuts* are the scanner's comment offsets on the block-comment suffixes (`None` elsewhere); *trailing* is
    ``(cuts or None, markers, backslash escapes)``, the scanner's cuts deciding where a `//` comment starts there
    and `strip_trailing_comment` everywhere else.
    """
    kept: list[CodeLine] = []
    offset = 0
    for lineno, (raw, whole) in enumerate(zip(text.splitlines(), text.splitlines(True)), 1):
        start, offset = offset, offset + len(whole)
        if _starts_comment(raw, start, markers, cuts):
            continue
        kept.append(CodeLine(lineno, _cut_trailing(raw, start, trailing) if trailing else raw))
    return kept


def _cut_trailing(raw: str, start: int, trailing: tuple) -> str:
    cuts, markers, escapes = trailing
    if cuts is None:
        return strip_trailing_comment(raw, markers, escapes=escapes)
    return _cut_comment(raw, start, cuts)


def _join_continuations(lines: Iterable[CodeLine]) -> list[CodeLine]:
    """Fold backslash-continued lines, keeping the first line's number.

    Delegates to `_scan_helpers.logical_lines`, which already owns this fold
    and carries the subtlety worth not re-deriving: a whole-line comment never
    continues, because bash ends a comment at the newline, so folding a
    trailing backslash inside one would glue the next line behind a `#`
    (#16414). A second fold here would be the duplication this module exists
    to end, one level down.
    """
    from tools.lint._scan_helpers import logical_lines

    numbers = [line.lineno for line in lines]
    folded = logical_lines("\n".join(line.text for line in lines))
    # `logical_lines` numbers against the text it was handed, which comment
    # removal has already perforated; map its indices back to the real file.
    return [CodeLine(numbers[i - 1] if 0 < i <= len(numbers) else i, body) for i, body in folded]


#: A ``<script>`` element (group 1, whole) or an HTML comment, whichever starts first. Markup has no line comments, so
#: the comment is its whole comment syntax; a script element is matched only so its body is kept, since a ``'<!--'``
#: in JavaScript is a string and not a comment. A comment that wraps a script element starts first and goes whole.
_HTML_SCRIPT_OR_COMMENT = re.compile(f"({SCRIPT_ELEMENT})|{HTML_COMMENT_PATTERN}", SCRIPT_ELEMENT_FLAGS)


def strip_html_comments(text: str) -> str:
    """*text* with every ``<!-- ... -->`` outside a ``<script>`` element removed, keeping its newlines so line numbers
    hold; script contents are left as they are, and an unclosed ``<!--`` stays as text."""
    return _HTML_SCRIPT_OR_COMMENT.sub(lambda m: m.group(1) or "\n" * m.group().count("\n"), text)


#: A tag: its attribute values are quoted strings, so a ``/*`` in ``placeholder="/logs/*"`` is data and a ``>`` in one
#: does not end it. An opening quote with no closing one is no tag.
_TAG = r"<[A-Za-z][^<>\"']*(?:(?:\"[^\"]*\"|'[^']*')[^<>\"']*)*>"

#: One construct of markup, whichever starts first: a script or style element (strings live in its body), an HTML
#: comment, a `/* */` comment, or a tag. Text between them is plain markup text, where a quote is just a character.
_MARKUP_TOKEN = re.compile(
    rf"(?P<elem>{SCRIPT_OR_STYLE_ELEMENT})|(?P<html>{HTML_COMMENT_PATTERN})|(?P<block>/\*.*?\*/)|(?P<tag>{_TAG})",
    SCRIPT_ELEMENT_FLAGS,
)


def _blank(text: str) -> str:
    """*text* with every character but its newlines turned into a space (its length kept, unlike a lexed comment's
    ``blank_block_comment``, which drops the delimiters)."""
    return re.sub(r"[^\n]", " ", text)


def _blank_code_comments(code: str, line_comments: bool) -> str:
    """The body of a ``<script>`` or ``<style>`` element with its closed `/* */` comments blanked, read by the
    string-aware lexer, once for the body (#22557). An unclosed ``/*`` stays as text. A script is JS, so a ``//``
    comment is one (a backtick in it opens no template that would hide a later `/* */`); CSS has none."""
    lexed = lex_js(code, line_comments=line_comments).pieces
    return "".join(
        _blank(piece) if kind == BLOCK_COMMENT and is_closed_block_comment(piece) else piece for kind, piece in lexed
    )


def _strip_markup_token(match: re.Match) -> str:
    """One ``_MARKUP_TOKEN`` match with its comments removed: an HTML comment goes (newlines kept), a `/* */` comment
    is blanked, a tag is data, and an element has its body read as code."""
    if match.group("elem") is not None:
        whole, start = match.group(), match.start()
        body = slice(match.start("elem_body") - start, match.end("elem_body") - start)
        is_script = match.group("elem_tag").lower() == "script"
        return whole[: body.start] + _blank_code_comments(whole[body], is_script) + whole[body.stop :]
    if match.group("html") is not None:
        return "\n" * match.group().count("\n")
    return _blank(match.group()) if match.group("block") is not None else match.group()


def strip_html_and_block_comments(text: str) -> str:
    """*text* with ``<!-- -->`` and ``/* */`` comments removed in ONE left-to-right pass, newlines kept.

    Whichever opener comes first wins, so ``/* <!-- */ live /* --> */`` keeps ``live``: two sequential passes would
    let the HTML pair swallow it. Quotes are strings only inside a tag (``placeholder="/logs/*"``) and in a
    ``<script>`` or ``<style>`` body (``'./*.vue'``, where `/* */` comments are still blanked but ``'<!--'`` is data);
    in plain markup text an apostrophe or a backtick is just a character, so ``Don't <!-- gone --> it's`` loses the
    comment (#22557). An unclosed opener stays as text."""
    return _MARKUP_TOKEN.sub(_strip_markup_token, text)


def code_text(source: str | Path, **kwargs) -> str:
    """`code_lines` rejoined, for callers that search the whole file at once.

    Use it wherever the claim is about what code does: a comment survives the code it describes, so it proves
    nothing. A check whose claim is that a comment exists, such as a pointer to the canonical file, reads the raw
    text instead. The two must not be merged (#15904).
    """
    return "\n".join(line.text for line in code_lines(source, **kwargs))


def iter_code_lines(source: str | Path, **kwargs) -> Iterator[CodeLine]:
    """Streaming form, for the call sites written against a generator."""
    yield from code_lines(source, **kwargs)
