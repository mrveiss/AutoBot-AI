# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where an unparsed TOOL_CALL starts and ends, judged one opening at a time (#23295, #23296).

The stored reply (``clean_reply_text``) and the answer check (``visible_answer``) both read the spans from here, so
they agree on what a call that has a closer takes with it. A tag quoted alone in backticks is a mention: it neither
opens nor closes a span.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import Iterator

from chat_workflow.thought_markers import fence_boundaries
from chat_workflow.tool_call_grammar import (
    TOOL_CALL_ATTEMPT_OPENING_RE,
    TOOL_CALL_COMPLETE_RE,
    TOOL_CALL_OPENING_RE,
    TOOL_CALL_TRUNCATED_OPENING_RE,
)

#: The pieces of an opening tag, read one after the other (``_whole_tag_end``). CodeQL ``py/redos`` reported one
#: pattern over all attributes, with its nested quantifiers, as open to exponential backtracking; this scan has none.
_TAG_HEAD_RE = re.compile(r"<\s*tool_?\s*call\b", re.IGNORECASE)
_ATTR_NAME_RE = re.compile(r"\s+[\w-]+")
_ATTR_EQUALS_RE = re.compile(r"\s*=\s*")
_BARE_VALUE_RE = re.compile(r"[^\s\"'>]+")
_TAG_CLOSE_RE = re.compile(r"\s*/?>")
#: A quoted value ends at the first quote followed by a blank, ``/`` or ``>``: an apostrophe inside it does not.
_CLOSING_QUOTE_RES = {'"': re.compile(r"\"(?=[\s/>])"), "'": re.compile(r"'(?=[\s/>])")}


#: A quoted value still ending after a ``>``, so that ``>`` was inside it: a params blob's ``}'>``, or a quote
#: and ``>`` ahead of any element.
_BLOB_END_RE = re.compile(r"\}\s*\\?[\"']\s*/?>")
_QUOTE_END_RE = re.compile(r"(?:[^<]|<(?![A-Za-z/]))*?[\"']\s*/?>")
#: The quote that opens ``params``, with its backslash when escaped; empty when the value is unquoted.
_PARAMS_QUOTE_RE = re.compile(r"\sparams\s*=\s*(\\?[\"']|)", re.IGNORECASE)
#: What may stand between a value's end and the ``/>``: whole quoted attributes holding no ``<`` or ``>``.
_TRAILING_ATTRS = r"(?:\s+[\w-]+\s*=\s*(\\?[\"'])(?:(?!\1)[^<>])*\1)*\s*/>\Z"


def _value_end(text: str, pos: int) -> int | None:
    """Where the attribute value at *pos* ends; None when there is no whole value there."""
    if closing := _CLOSING_QUOTE_RES.get(text[pos : pos + 1]):
        value = closing.search(text, pos + 1)
    else:
        value = _BARE_VALUE_RE.match(text, pos)
    return value.end() if value else None


def _whole_tag_end(text: str, start: int) -> int | None:
    """Where the opening tag at *start* ends, read attribute by attribute, so a ``>`` or ``/>`` inside a quoted
    value does not end it; None when it cannot be read. Every attribute needs a value, so words of a value cut
    short by an apostrophe are not read as attributes. Linear: the scan never goes back."""
    head = _TAG_HEAD_RE.match(text, start)
    if not head:
        return None
    pos = head.end()
    while name := _ATTR_NAME_RE.match(text, pos):
        equals = _ATTR_EQUALS_RE.match(text, name.end())
        value_end = _value_end(text, equals.end()) if equals else None
        if value_end is None:
            break
        pos = value_end
    close = _TAG_CLOSE_RE.match(text, pos)
    return close.end() if close else None


def _tag_end(text: str, opening: re.Match) -> int:
    """Where *opening*'s tag really ends; its first ``>`` when its attributes cannot be read."""
    whole = _whole_tag_end(text, opening.start())
    return opening.end() if whole is None else whole


def _is_mention(text: str, start: int, end: int) -> bool:
    """True for a tag with a backtick on each side: prose about the tag."""
    return start > 0 and text[start - 1] == "`" and text[end : end + 1] == "`"


def _closers(text: str, start: int, stop: int) -> Iterator[re.Match]:
    """Each closer between *start* and *stop* that is not a mention."""
    for closer in TOOL_CALL_COMPLETE_RE.finditer(text, start, stop):
        if not _is_mention(text, closer.start(), closer.end()):
            yield closer


def _code_region(bounds: list[int], pos: int) -> int:
    """Which fenced block *pos* is in, by ``fence_boundaries``; 0 for any position outside all of them."""
    index = bisect_right(bounds, pos)
    return index if index % 2 else 0


def _value_ended(tag: str) -> bool:
    """True when a value visibly ends before the ``/>`` of *tag*: the quote that opened ``params``, or ``}`` when
    ``params`` is unquoted; any quote or ``}`` when there is no ``params``. Only blanks and whole quoted
    attributes may stand between that end and the ``/>``."""
    params = _PARAMS_QUOTE_RE.search(tag)
    end = re.escape(params.group(1) or "}") if params else r"[\"'}]"
    return re.search(end + _TRAILING_ATTRS, tag) is not None


def _self_closes(text: str, start: int, end: int, stop: int) -> bool:
    """True when the tag from *start* to *end* closes itself. A readable tag is one ``_whole_tag_end`` reads; an
    unreadable one ends at its first ``>``. A value closes later when its end still follows, before *stop*.

    ====  ==========  ========  ====================  ==================  ============
    cell  tag         ends in   before the ``/>``     value closes later  self-closing
    ====  ==========  ========  ====================  ==================  ============
    1     readable    ``/>``    anything              not asked           yes
    2     unreadable  ``/>``    a value's end         no                  yes
    3     unreadable  ``/>``    no value's end        no                  no
    4     unreadable  ``/>``    anything              yes                 no
    5     either      ``>``     anything              not asked           no
    ====  ==========  ========  ====================  ==================  ============

    "A value's end" is ``_value_ended``. Cell 3 is a generation cut off inside a value (``echo <br/>``). Known
    limit: a cut-off value whose own quote stands before an inner ``/>``, with at most whole quoted attributes
    between them, reads as cell 1 or 2.
    """
    if not text.endswith("/>", 0, end):
        return False
    if _whole_tag_end(text, start) is not None:
        return True
    if not _value_ended(text[start:end]):
        return False
    return not (_BLOB_END_RE.search(text, end, stop) or _QUOTE_END_RE.match(text, end, stop))


def unparsed_call_spans(text: str, fence: str | None = None) -> Iterator[tuple[int, int, bool]]:
    """``(start, end, closed)`` of each unparsed call in *text*, which holds no parsed one.

    A closed span runs from the opening tag through its own closer, or is a self-closing tag. An unclosed one runs
    to the next opening, or to the end: a later call's closer is never taken for it, nor is one in another code
    block than the opening's. *fence* is a fence already open where *text* starts.
    """
    pos, bounds = 0, fence_boundaries(text, fence)
    while opening := (
        TOOL_CALL_ATTEMPT_OPENING_RE.search(text, pos) or TOOL_CALL_TRUNCATED_OPENING_RE.search(text, pos)
    ):
        start, pos = opening.start(), _tag_end(text, opening)
        if _is_mention(text, start, pos):
            continue
        following = TOOL_CALL_ATTEMPT_OPENING_RE.search(text, pos)
        stop = following.start() if following else len(text)
        if _self_closes(text, start, pos, stop):
            yield start, pos, True
            continue
        home = _code_region(bounds, start)
        closer = next((c for c in _closers(text, pos, stop) if _code_region(bounds, c.start()) == home), None)
        pos = closer.end() if closer else stop
        yield start, pos, closer is not None


def _closes_bare_tag(text: str, start: int, end: int) -> bool:
    """True for a bare tag, not a mention, with a closer before the next opening."""
    following = TOOL_CALL_OPENING_RE.search(text, end)
    stop = following.start() if following else len(text)
    return not _is_mention(text, start, end) and next(_closers(text, end, stop), None) is not None


def _mark_call_openings(text: str, mark: str) -> str:
    """*text* with each call's opening tag replaced by *mark*; a bare tag in prose stays (#23295)."""
    out, pos, scan = [], 0, 0
    while opening := TOOL_CALL_OPENING_RE.search(text, scan):
        start, scan = opening.start(), _tag_end(text, opening)
        if TOOL_CALL_ATTEMPT_OPENING_RE.match(text, start) or _closes_bare_tag(text, start, scan):
            out += [text[pos:start], mark]
            pos = scan
    return "".join([*out, text[pos:]])


def mark_unparsed_calls(text: str, mark: str, fence: str | None = None) -> str:
    """*text*, which holds no parsed call, with its unparsed calls and stray call tags replaced by *mark*.

    A closed call goes whole. An unclosed one loses only its tags: what follows it may be prose, never deleted.
    *fence* is a fence already open where *text* starts.
    """
    out, pos = [], 0
    for start, end, closed in unparsed_call_spans(text, fence):
        if closed:
            out += [text[pos:start], mark]
            pos = end
    remaining = "".join([*out, text[pos:]])
    return TOOL_CALL_COMPLETE_RE.sub(mark, _mark_call_openings(remaining, mark))
