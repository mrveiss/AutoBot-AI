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
from typing import Iterator

from chat_workflow.tool_call_grammar import (
    TOOL_CALL_ATTEMPT_OPENING_RE,
    TOOL_CALL_COMPLETE_RE,
    TOOL_CALL_OPENING_RE,
    TOOL_CALL_TRUNCATED_OPENING_RE,
)

#: An opening tag read attribute by attribute, so a ``>`` or ``/>`` inside a quoted value does not end it. A value
#: ends at the first quote followed by a blank, ``/`` or ``>``: an apostrophe inside it does not.
_WHOLE_TAG_RE = re.compile(
    r"<\s*tool_?\s*call\b"
    r"(?:\s+[\w-]+(?:\s*=\s*(?:\"(?:[^\"]|\"(?![\s/>]))*\"(?=[\s/>])|'(?:[^']|'(?![\s/>]))*'(?=[\s/>])"
    r"|[^\s\"'>]+))?)*"
    r"\s*/?>",
    re.IGNORECASE,
)


def _tag_end(text: str, opening: re.Match) -> int:
    """Where *opening*'s tag really ends; its first ``>`` when its attributes cannot be read."""
    whole = _WHOLE_TAG_RE.match(text, opening.start())
    return whole.end() if whole else opening.end()


def _is_mention(text: str, start: int, end: int) -> bool:
    """True for a tag with a backtick on each side: prose about the tag."""
    return start > 0 and text[start - 1] == "`" and text[end : end + 1] == "`"


def _closer(text: str, start: int, stop: int) -> re.Match | None:
    """The first closer between *start* and *stop* that is not a mention."""
    for closer in TOOL_CALL_COMPLETE_RE.finditer(text, start, stop):
        if not _is_mention(text, closer.start(), closer.end()):
            return closer
    return None


def unparsed_call_spans(text: str) -> Iterator[tuple[int, int, bool]]:
    """``(start, end, closed)`` of each unparsed call in *text*, which holds no parsed one.

    A closed span runs from the opening tag through its own closer, or is a self-closing tag. An unclosed one runs
    to the next opening, or to the end: a later call's closer is never taken for it.
    """
    pos = 0
    while opening := (
        TOOL_CALL_ATTEMPT_OPENING_RE.search(text, pos) or TOOL_CALL_TRUNCATED_OPENING_RE.search(text, pos)
    ):
        start, pos = opening.start(), _tag_end(text, opening)
        if _is_mention(text, start, pos):
            continue
        if _WHOLE_TAG_RE.match(text, start) and text[:pos].endswith("/>"):
            yield start, pos, True
            continue
        following = TOOL_CALL_ATTEMPT_OPENING_RE.search(text, pos)
        stop = following.start() if following else len(text)
        closer = _closer(text, pos, stop)
        pos = closer.end() if closer else stop
        yield start, pos, closer is not None


def _closes_bare_tag(text: str, start: int, end: int) -> bool:
    """True for a bare tag, not a mention, with a closer before the next opening."""
    following = TOOL_CALL_OPENING_RE.search(text, end)
    stop = following.start() if following else len(text)
    return not _is_mention(text, start, end) and _closer(text, end, stop) is not None


def _mark_call_openings(text: str, mark: str) -> str:
    """*text* with each call's opening tag replaced by *mark*; a bare tag in prose stays (#23295)."""
    out, pos, scan = [], 0, 0
    while opening := TOOL_CALL_OPENING_RE.search(text, scan):
        start, scan = opening.start(), _tag_end(text, opening)
        if TOOL_CALL_ATTEMPT_OPENING_RE.match(text, start) or _closes_bare_tag(text, start, scan):
            out += [text[pos:start], mark]
            pos = scan
    return "".join([*out, text[pos:]])


def mark_unparsed_calls(text: str, mark: str) -> str:
    """*text*, which holds no parsed call, with its unparsed calls and stray call tags replaced by *mark*.

    A closed call goes whole. An unclosed one loses only its tags: what follows it may be prose, never deleted.
    """
    out, pos = [], 0
    for start, end, closed in unparsed_call_spans(text):
        if closed:
            out += [text[pos:start], mark]
            pos = end
    remaining = "".join([*out, text[pos:]])
    return TOOL_CALL_COMPLETE_RE.sub(mark, _mark_call_openings(remaining, mark))
