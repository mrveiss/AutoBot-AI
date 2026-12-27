# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Canonical `<TOOL_CALL ...>...</TOOL_CALL>` grammar for chat_workflow.

Single source of truth for every regex the tool-call pipeline uses to
recognize, normalize, detect completion of, and (defensively) strip the
`<TOOL_CALL name="..." params='...'>description</TOOL_CALL>` tag emitted
by LLMs mid-response. Issue #11693 consolidates six regexes that
previously lived independently in `chat_workflow/tool_handler.py` and
`chat_workflow/manager.py` — they had to be kept manually in sync
("kept in sync with ..." comments) and had already drifted once (#11666
was a partial fix precisely because the parser and the completion
detector disagreed).

Grammar overview
-----------------
Real models frequently emit a *malformed* close: missing the trailing
`>` (#11545), or truncating `_CALL` entirely to a bare `</TOOL` (#11552),
sometimes followed by a hallucinated "success" sentence. Every pattern
below tolerates those variants while still refusing to treat a stray
`</tool>` in ordinary prose (HTML/XML chat) as a tool call.

- ``TOOL_CALL_OPENING_RE`` — detects a well-formed
  ``<TOOL_CALL name=... params=...>`` opening tag. Used as the
  *structural anchor* that gates the bare-close detector below (a bare
  ``</tool`` only means anything once a real open tag is already in the
  buffer).
- ``TOOL_CALL_BARE_CLOSE_RE`` — matches a truncated ``</tool`` close
  (missing ``_CALL`` and/or ``>``). Only meaningful when
  ``TOOL_CALL_OPENING_RE`` also matched the same buffer (see
  ``manager._check_tool_call_completion``).
- ``TOOL_CALL_COMPLETE_RE`` — the primary "has this tool call finished
  streaming" detector: ``</tool_call``, ``</TOOL_CALL``, ``</TOOL_ CALL``,
  trailing ``>`` optional. Used to stop the stream before a hallucinated
  success line renders.
- ``TOOL_CALL_OPEN_RE`` / ``TOOL_CALL_CLOSE_RE`` — cosmetic normalizers
  that collapse an accidental space in ``<TOOL_ CALL`` / ``</TOOL_ CALL>``
  back to the canonical spelling before parsing (Issue #332).
- ``TOOL_CALL_PATTERN`` — the FULL parser: captures ``name``, the quoted
  ``params`` JSON/literal blob, and the free-text ``description``.
  Tolerates every close variant above (``</tool_call>``, ``</TOOL_CALL``,
  ``</TOOL``, ``</TOOL_ CALL>``, ...) via
  ``</tool(?:_?\\s*call\\b|\\b)\\s*>?``.

Cosmetic safety net
--------------------
``strip_unparsed_tool_tags`` removes a raw ``<TOOL_CALL ...>`` /
``</TOOL_CALL`` fragment from user-visible text ONLY when a well-formed
OPEN tag is present with no corresponding FULL-pattern match anywhere in
the same text — i.e. the tag genuinely never parsed into a tool call and
would otherwise leak to the user (#11545 cosmetic ask). Well-formed calls
that did parse are left untouched, so already-executed tool calls
elsewhere in the same buffer are unaffected.
"""

from __future__ import annotations

import html
import json
import re
from functools import partial
from typing import Optional

from chat_workflow.text_spelling import Edit, Spelling, apply_edits

# Issue #380 / #11693: cosmetic normalizers — collapse an accidental space
# in the tag spelling (`<TOOL_ CALL` / `</TOOL_ CALL>`) before parsing.
TOOL_CALL_OPEN_RE = re.compile(r"<TOOL_\s+CALL")
TOOL_CALL_CLOSE_RE = re.compile(r"</TOOL_\s+CALL>")

# Issue #727 / #11545: primary "has the tool call tag closed" detector, used
# to stop streaming before a hallucinated success line renders. The
# trailing `>` is optional — some models emit `</TOOL_CALL` + newline/prose
# without it. `\b` keeps `</tool_callable` from matching.
TOOL_CALL_COMPLETE_RE = re.compile(r"</\s*tool_?\s*call\b\s*>?", re.IGNORECASE)

# #11552: chat models frequently TRUNCATE the close to a bare `</TOOL`
# (dropping `_CALL`) and then hallucinate a success line. A bare `</tool…`
# also appears in legitimate prose (HTML/XML/JSX talk), and this detector
# has no structural anchor on its own — so it only counts as a completed
# tool call when TOOL_CALL_OPENING_RE has already matched a well-formed
# opening tag in the same buffer (the only way a real truncated call can
# occur). `\b` after `tool` keeps `</tool_call` (handled above) and
# `</toolbox` from matching here.
TOOL_CALL_BARE_CLOSE_RE = re.compile(r"</\s*tool\b", re.IGNORECASE)
TOOL_CALL_OPENING_RE = re.compile(r"<\s*tool_?\s*call\b[^>]*>", re.IGNORECASE)
# #23295: every opening except a bare `<TOOL_CALL>` mentioned in prose: it has attributes or a self-closing slash, or
# a payload follows it (JSON, a nested element, a fence or `fn(`). `call_opening_re` also counts one with a closer.
TOOL_CALL_ATTEMPT_OPENING_RE = re.compile(
    r"<\s*tool_?\s*call\b(?:(?!\s*>)[^>]*>|\s*>(?=\s*(?:[{\[<]|```|[\w.]+\()))", re.IGNORECASE
)
# #21843: generation cut off inside the opening tag (no `>` before the end of the text). Anchored to the end and to
# a first attribute (`name=`, `tool=`) so prose that merely mentions the tag is not mistaken for a truncated call.
TOOL_CALL_TRUNCATED_OPENING_RE = re.compile(r"<\s*tool_?\s*call\s+[\w-]+\s*=[^>]*\Z", re.IGNORECASE)

# Issue #650 / #11545 / #11552: pre-compiled FULL parser (perf + single
# source of truth). Handles both uppercase and lowercase TOOL_CALL tags
# with nested JSON in params. The close tolerates `</TOOL[_[ ]CALL][>]`:
# `_CALL` and the trailing `>` are both optional. Requires a word boundary
# after `tool` (either the proper `_call\b` continuation, or `\b` when
# `_CALL` is dropped) so `</tool_callable…`/`</toolbox…` never match; the
# opening tag (`<TOOL_CALL name=… params=…>`) is still required, so a bare
# `</tool>` in prose can never match on its own.
TOOL_CALL_PATTERN = re.compile(
    r'<tool_call\s+name="([^"]+)"\s+params=(["\'])(.+?)\2>([^<]*)</tool(?:_?\s*call\b|\b)\s*>?',
    re.IGNORECASE | re.DOTALL,
)

# Issue #18065 (second root cause): BRACKET SHAPE. Every pattern above hardcodes
# `<` and `>`. A model that emits SQUARE brackets -- `[TOOL_CALL name=… params=…]`,
# `[/TOOL_CALL]`, or the mixed `[/TOOL_CALL>` seen live -- matches none of them, so
# the call is never executed AND the raw markup is never stripped: a square-bracket
# tag fails `TOOL_CALL_OPENING_RE`, which is the guard `strip_unparsed_tool_tags`
# returns early on. One unhandled bracket shape therefore loses the action and
# shows the user the markup.
#
# The fix normalises the SHAPE and changes nothing else, which is the same move
# `TOOL_CALL_OPEN_RE`/`TOOL_CALL_CLOSE_RE` already make for a stray space. Bracket
# shape is not a security boundary: the angle form already executes and tool
# authorisation lives elsewhere, so refusing to parse `[` would only drop a call
# the model meant to make -- a swallowed error wearing a safety costume.
#
# ANCHORING IS THE WHOLE DESIGN, because `[` is markdown. Neither pattern matches
# a bare bracket:
#   * the close requires the literal `TOOL_CALL` token right after `[/`;
#   * the open rewrites `[` ONLY when `TOOL_CALL` follows it, and finds the tag's
#     terminator by anchoring on the closing QUOTE of `params=` -- never on the
#     first `]`, which would cut `params='{"a":[1,2]}'` in half.
# `[the docs](url)`, `[a list][1]`, `[THOUGHT]`, `[1,2,3]` and `[toolbox]` are all
# left untouched, and angle-bracket input is unchanged (the normaliser is
# idempotent), both of which are asserted in tool_call_grammar_bracket_test.py.
TOOL_CALL_SQUARE_CLOSE_RE = re.compile(r"\[\s*/\s*tool_?\s*call\b\s*[\]>]?", re.IGNORECASE)
TOOL_CALL_SQUARE_OPEN_RE = re.compile(r"\[(?=\s*tool_?\s*call\b)", re.IGNORECASE)
TOOL_CALL_PARAMS_RE = re.compile(r"<\s*tool_?\s*call\b[^\]<>]*?params=([\"'])", re.IGNORECASE)
#: Per params quote: what closes the tag right after a JSON object.
_AFTER_OBJECT = {q: re.compile(rf"\s*{q}\s*([\]>])") for q in "\"'"}
#: Per params quote, for params that are not valid JSON: the end of the tag after a ``}``, else after any quote.
#: A ``']`` inside the object (``input[type='password']``) has no ``}`` before it, so it is not the end.
_TAG_ENDS = {q: (re.compile(rf"\}}\s*{q}\s*([\]>])"), re.compile(rf"{q}\s*([\]>])")) for q in "\"'"}
_BLANK_RE = re.compile(r"\s*")
_JSON = json.JSONDecoder(strict=False)  # the parser of the params takes raw newlines inside strings too
_FIRST_WINDOW = 512
_CUT_MARGIN = 16  # an error this close to a window's end may only be the window's doing
#: Characters all JSON reads of one text may look at: a multiple of its length, so hostile text stays linear.
_READS_PER_CHAR = 8
_READS_FLOOR = 4096


class _ObjectReader:
    """Finds where the JSON object opening a tag's params ends, reading a window that grows only as needed."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.budget = _READS_PER_CHAR * len(text) + _READS_FLOOR

    def end_of_object(self, start: int) -> Optional[int]:
        """The position after the object at *start*, or ``None`` when there is no valid one or no budget left."""
        begin = _BLANK_RE.match(self.text, start).end()
        if not self.text.startswith("{", begin):
            return None
        size = _FIRST_WINDOW
        while self.budget > 0:
            window = self.text[begin : begin + size]
            self.budget -= len(window)
            try:
                return begin + _JSON.raw_decode(window)[1]
            except json.JSONDecodeError as err:
                near_end = err.msg.startswith("Unterminated") or err.pos >= len(window) - _CUT_MARGIN
                if not (near_end and begin + size < len(self.text)):
                    return None
            except (ValueError, RecursionError):  # a number past the interpreter's digit limit is a ValueError
                return None
            size *= 4
        return None


def decode_reply(text: str) -> str:
    """The entity decoding a reply gets before its calls are parsed: execution and masking share this one."""
    return html.unescape(text)


def _sub_edits(pattern: re.Pattern, new: str, text: str) -> list[Edit]:
    return [(match.start(), match.end(), new) for match in pattern.finditer(text)]


def _square_tag_edits(text: str) -> list[Edit]:
    """The `]` that ends each opening tag, as `>`.

    Params that are a JSON object end where the object does, whatever their strings hold. Other params are
    searched for the end, each tag only up to the next one.
    """
    tags = list(TOOL_CALL_PARAMS_RE.finditer(text))
    reader = _ObjectReader(text)
    edits: list[Edit] = []
    past = 0
    for tag, following in zip(tags, [*(t.start() for t in tags[1:]), len(text)]):
        if tag.start() < past:  # an opening written inside the previous tag's params
            continue
        quote = tag.group(1)
        stop = reader.end_of_object(tag.end())
        end = None if stop is None else _AFTER_OBJECT[quote].match(text, stop)
        if end:
            past = end.end()
        else:
            after_object, after_quote = _TAG_ENDS[quote]
            end = after_object.search(text, tag.end(), following) or after_quote.search(text, tag.end(), following)
        if end and end.group(1) == "]":
            edits.append((end.start(1), end.end(1), ">"))
    return edits


#: The rewrites of each normalisation, in order: the one list the plain and the position-keeping readings share.
_BRACKET_PASSES = (
    partial(_sub_edits, TOOL_CALL_SQUARE_CLOSE_RE, "</TOOL_CALL>"),
    partial(_sub_edits, TOOL_CALL_SQUARE_OPEN_RE, "<"),
    _square_tag_edits,
)
_TEXT_PASSES = (
    partial(_sub_edits, TOOL_CALL_OPEN_RE, "<TOOL_CALL"),
    partial(_sub_edits, TOOL_CALL_CLOSE_RE, "</TOOL_CALL>"),
    *_BRACKET_PASSES,
)


def normalize_tool_call_text(text: str) -> str:
    """ALL cosmetic tag normalisation, in one place (#332, #380, #18065).

    Was three independent `.sub()` calls at the caller in `chat_workflow.manager`,
    which is how the bracket case came to be missing from one path and present on
    another: normalisation that lives at a call site has to be remembered at every
    other call site. The spelling a tag may take is now decided here, so a new
    tolerance is added once and every caller inherits it.
    """
    if not text:
        return text
    for edits_of in _TEXT_PASSES:
        text = apply_edits(text, edits_of(text))
    return text


def respelled(text: str) -> Spelling:
    """:func:`normalize_tool_call_text` of *text* that keeps where each character was written."""
    reading = Spelling.of(text)
    for edits_of in _TEXT_PASSES:
        reading = reading.rewrite(edits_of(reading.text))
    return reading


def normalize_tool_call_brackets(text: str) -> str:
    """Rewrite square/mixed-bracket TOOL_CALL tags to the angle-bracket spelling.

    Cosmetic in the same sense as the space normalisers: it changes the tag's
    punctuation so the real parser can see it, and touches nothing else. Safe on
    text with no tool call, and idempotent on text that already uses `<`/`>`.
    """
    if not text:
        return text
    for edits_of in _BRACKET_PASSES:
        text = apply_edits(text, edits_of(text))
    return text


def call_opening_re(text: str) -> re.Pattern:
    """The openings in *text* that are calls. Only a bare tag (no attributes, body or closer) is prose (#23295)."""
    return TOOL_CALL_OPENING_RE if TOOL_CALL_COMPLETE_RE.search(text) else TOOL_CALL_ATTEMPT_OPENING_RE


def strip_unparsed_tool_tags(text: str) -> str:
    """Remove a raw, never-parsed `<TOOL_CALL ...>` fragment from user-visible text.

    #11545 (cosmetic): guarded to only fire when a well-formed OPEN tag is
    present with no corresponding FULL-pattern match anywhere in `text` —
    i.e. the tag genuinely failed to parse into a tool call and would
    otherwise leak raw markup to the user. Leaves already-parsed tool
    calls (and text with no tag at all) untouched.
    """
    # Normalise the bracket SHAPE first (#18065). `strip_unparsed_tool_tags` is
    # called on `llm_response` in `manager._build_final_response_entry`, which
    # does NOT pass through `manager._normalize_tool_call_text` -- the two are on
    # different paths, so relying on the caller to have normalised would leave the
    # leak open on exactly the path a user reads.
    text = normalize_tool_call_brackets(text)
    opening_re = call_opening_re(text)
    if not opening_re.search(text):
        # A DANGLING CLOSE with no opening tag (#18065). This is the shape actually
        # reported from a live session -- a bare `[/TOOL_CALL>` sitting in the reply
        # -- and normalising its brackets alone does not remove it, because this
        # early return fires first. Returning here was right while the only concern
        # was an unparsed OPEN tag; it makes a stray close permanently visible.
        #
        # Only the full `TOOL_CALL` token is removed, never the bare `</tool` that
        # `TOOL_CALL_BARE_CLOSE_RE` deliberately refuses to act on alone: that one
        # occurs in ordinary HTML/XML/JSX prose, and `</TOOL_CALL>` does not.
        if TOOL_CALL_COMPLETE_RE.search(text):
            return re.sub(r"\n{3,}", "\n\n", TOOL_CALL_COMPLETE_RE.sub("", text)).strip()
        return text
    if TOOL_CALL_PATTERN.search(text):
        return text
    stripped = opening_re.sub("", text)
    stripped = TOOL_CALL_COMPLETE_RE.sub("", stripped)
    stripped = re.sub(r"\n{3,}", "\n\n", stripped)
    return stripped.strip()
