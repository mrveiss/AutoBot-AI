# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delta framing for streamed reply text (#23257).

Default stream: every chunk of a reply carries the whole text so far, cleaned again from the start, so bytes and
CPU grow as O(n^2) over a reply. A client that sends ``stream_format: "delta"`` on the message request opts into:

* ``content_mode: "delta"`` frames, each carrying only the newly settled text, with a per-message ``seq`` (1, 2, ...);
* ``content_mode: "replace"`` frames (a message that was updated, not streamed, or filtered): the full text, which
  replaces what the client has; once a message sent one, all its later frames are ``replace`` frames;
* one ``content_mode: "final"`` frame per message, exactly once, with the next ``seq`` and the full cleaned text.
  The client replaces its text with it. It is sent when the reply's ``segment_complete`` arrives, when another
  message starts streaming, or at the end of the stream (also on a workflow error, before the error event; a
  cancelled request cannot yield). A chunk of a message after its final is sent as a ``replace`` frame with the
  full text, marked ``after_final: true``, so the client never appends to text the final already holds.

A client that does not opt in gets the cumulative frames unchanged (no ``content_mode`` key). The saved reply never
comes from these frames: persistence reads the raw accumulated text, and the final frames are made after the
workflow has yielded, so they never reach it.

Exactness: the concatenated deltas plus the cleaned held-back tail equal ``unwrap_invented_tags`` of the whole reply,
for every chunking, because the cleaner cuts only where no construct crosses the cut. The one exception is a
construct that stays open longer than ``AUTOBOT_CHAT_DELTA_HOLD_MAX_CHARS``: it is then released as literal text so
deltas keep flowing, and the ``final`` frame, not the deltas, is authoritative.

What is held back: inside an open code fence nothing but a trailing line that could still be its closer, so code
streams as it arrives; a backtick run that can still pair or grow, only to the end of its line; a possible fence
line, to its newline; and an unpaired tag opener, to its closer or the cap.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from autobot_shared.env_utils import env_int
from chat_workflow.thought_markers import (
    _INVENTED_PAIR_RE,
    backtick_runs,
    pair_backtick_runs,
    scan_code_regions,
    unwrap_invented_tags,
)

STREAM_FORMAT_DELTA = "delta"
STREAM_FORMAT_CUMULATIVE = "cumulative"
STREAM_FORMATS = frozenset({STREAM_FORMAT_DELTA, STREAM_FORMAT_CUMULATIVE})
CONTENT_MODE_DELTA = "delta"
CONTENT_MODE_REPLACE = "replace"
CONTENT_MODE_FINAL = "final"
SEGMENT_COMPLETE_TYPE = "segment_complete"

#: Longest tail the cleaner holds back for one open construct before releasing it as literal text.
HOLD_MAX_CHARS = env_int("AUTOBOT_CHAT_DELTA_HOLD_MAX_CHARS", 4096)

#: A bracket word the end of the text may still grow into (``[``, ``[ERR``, ``[ERROR]``, ``[/ERROR``).
_PARTIAL_TAG_RE = re.compile(r"\[/?(?:[A-Z][A-Z0-9_]{0,31})?\]?\Z")
#: An opener the pair regex could pair with a later closer (same name and lookahead rules).
_OPENER_RE = re.compile(r"\[([A-Z][A-Z0-9_]{1,31})\](?![(:])")
_BLANKS_RE = re.compile(r"[ \t]*\Z")
_FENCE_START_RE = re.compile(r"[ \t]*(`{3,}|~{3,})")
_PARTIAL_FENCE_RE = re.compile(r"[ \t]*~+\Z")  # a tilde run at a line start: its length still sets the closer
#: What the line holding the cut is, once the text before it is gone: its start, or somewhere after a real character.
_MID_LINE = "x"

Hold = Tuple[int, int]  # (index the text is not settled from, length of the token that blocks it)


def _closer_like(line: str, fence: str) -> bool:
    """True when a partial line in an open fence is still only blanks and the fence character: a closer may follow."""
    return re.fullmatch(rf"[ \t]*{re.escape(fence[0])}*[ \t\r]*", line) is not None


def _unresolved_run(line: str) -> Optional[Hold]:
    """The first backtick run of a partial *line* a later chunk could still pair, close or lengthen, or None."""
    runs = backtick_runs(line)
    growing = bool(runs) and runs[-1][1] == len(line)
    decided = runs[:-1] if growing else runs
    for opener, partner in pair_backtick_runs(decided):
        if partner is None:
            return decided[opener][0], decided[opener][1] - decided[opener][0]
    return (runs[-1][0], runs[-1][1] - runs[-1][0]) if growing else None


def _line_hold(text: str) -> Optional[Hold]:
    """Where the unterminated last line of *text* is not settled: it may still be a fence line, closer or span."""
    start = text.rfind("\n") + 1
    line = text[start:]
    if not line:
        return None
    fence = scan_code_regions(text[:start])[1]
    if fence:
        return (start, len(line)) if _closer_like(line, fence) else None
    if _BLANKS_RE.fullmatch(line) or _PARTIAL_FENCE_RE.fullmatch(line):
        return start, len(line)
    if (opener := _FENCE_START_RE.match(line)) and opener.group(1)[0] == "`":
        return start, len(opener.group(1))  # its info string may still gain a backtick: then it is an inline span
    run = _unresolved_run(line)
    return (start + run[0], run[1]) if run else None


def _tag_hold(masked: str, at_end: bool) -> Optional[Hold]:
    """The first tag construct in *masked* a later chunk could still change, or None.

    A partial tag at the end, an opener outside every pair (its closer may yet arrive), or, when *masked* ends the
    whole text (*at_end*), a pair ending there (the next character may be ``(`` or ``:``, which cancels the pair).
    """
    holds: List[Hold] = []
    if partial := _PARTIAL_TAG_RE.search(masked):
        holds.append((partial.start(), len(partial.group())))
    spans = [(m.start(), m.end()) for m in _INVENTED_PAIR_RE.finditer(masked)]
    if at_end and spans and spans[-1][1] == len(masked):
        holds.append((spans[-1][0], len(_OPENER_RE.match(masked, spans[-1][0]).group())))
    for opener in _OPENER_RE.finditer(masked):
        if not any(start <= opener.start() < end for start, end in spans):
            holds.append((opener.start(), opener.end() - opener.start()))
            break
    return min(holds) if holds else None


def hold_point(raw: str, prefix: str = "") -> Hold:
    """``(cut, token length)``: ``raw[:cut]`` is settled (no construct crosses the cut), the rest is held.

    *prefix* is the state the text continues from: an open fence line, and ``_MID_LINE`` when the cut fell inside a
    line. ``cut == len(raw)`` means everything is settled (token length 0). The cut moves back to the first
    construct that the text before it leaves unfinished, until the text before it is finished on its own: an
    unfinished line (a possible fence or closer line, a backtick run that can still pair or grow), a partial tag,
    an opener with no confirmed closer, a pair ending at the very end. Inside an open fence only a line that could
    still be its closer is held, so code streams as it arrives.
    """
    text = prefix + raw
    cut, token = len(text), 0
    while hold := _line_hold(text[:cut]) or _tag_hold(scan_code_regions(text[:cut])[0], cut == len(text)):
        cut, token = hold
    return max(cut - len(prefix), 0), token


class IncrementalCleaner:
    """``unwrap_invented_tags`` over a growing text, emitting each settled piece once.

    Each feed re-analyses only the held-back raw tail plus the new chunk, cuts at the first construct that crosses
    the end (see ``hold_point``), emits the cleaned settled prefix and keeps the raw tail verbatim. No construct
    crosses a cut, so cleaning the prefix and the tail separately composes: ``"".join(feeds) + remainder()`` equals
    ``unwrap_invented_tags`` of everything fed. What the cut leaves behind (an open fence, a mid-line position) is
    carried as a short prefix put in front of the next analysis, so line-anchored fences read as they do in the
    whole text. A tail longer than ``HOLD_MAX_CHARS`` releases its blocking token as literal (deltas then stop being
    exact; the final frame is authoritative), which bounds the work per chunk.
    """

    def __init__(self) -> None:
        self._held = ""
        self._prefix = ""

    def feed(self, raw: str) -> str:
        """The cleaned text that *raw* settles, in order after everything fed before."""
        text, out = self._held + raw, []
        cut, token = hold_point(text, self._prefix)
        while token and len(text) - cut > HOLD_MAX_CHARS:
            out.append(self._settle(text[: cut + token], token))
            text = text[cut + token :]
            cut, token = hold_point(text, self._prefix)
        out.append(self._settle(text[:cut]))
        self._held = text[cut:]
        return "".join(out)

    def remainder(self) -> str:
        """The cleaned held-back tail: what the end of the stream still owes (the final frame carries it)."""
        return unwrap_invented_tags(self._prefix + self._held)[len(self._prefix) :]

    def _settle(self, piece: str, literal: int = 0) -> str:
        """*piece* cleaned (its last *literal* characters kept as they are), and the state it leaves behind."""
        if not piece:
            return ""
        prefix, settled = self._prefix, piece[: len(piece) - literal]
        cleaned = unwrap_invented_tags(prefix + settled)[len(prefix) :] + piece[len(settled) :]
        fence = scan_code_regions(prefix + piece)[1]
        self._prefix = (fence + "\n" if fence else "") + ("" if piece.endswith("\n") else _MID_LINE)
        return cleaned


class DeltaStream:
    """The messages of one request that are mid-stream, so each gets its final frame once, when it ends."""

    def __init__(self) -> None:
        self._open: Dict[str, Any] = {}
        self._closed: Set[str] = set()

    def track(self, message: Any) -> None:
        """Record *message* (a ``StreamingMessage``) as having sent delta frames not yet closed by a final."""
        if message.id not in self._closed:
            self._open[message.id] = message

    def is_closed(self, message_id: str) -> bool:
        """True once the message's final frame was made."""
        return message_id in self._closed

    def process(self, frame: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The dicts to send for one workflow dict: the final frames of the messages it ends, then the frame.

        A message ends at its ``segment_complete`` or when another message starts streaming deltas; unrelated frames
        (notices, tool output) end nothing. The manager streams one message at a time; if two did interleave, the
        earlier would end early and its later chunks would arrive as ``after_final`` replace frames.
        """
        meta = frame.get("metadata") or {}
        if meta.get("content_mode") == CONTENT_MODE_DELTA:
            ended = [mid for mid in self._open if mid != frame.get("id")]
        elif frame.get("type") == SEGMENT_COMPLETE_TYPE:
            ended = [meta.get("message_id")]
        else:
            ended = []
        return self._finals(ended) + [frame]

    def finish(self) -> List[Dict[str, Any]]:
        """Final frames for every message still open (the stream is over)."""
        return self._finals(list(self._open))

    def _finals(self, ids: List[Optional[str]]) -> List[Dict[str, Any]]:
        out = []
        for mid in ids:
            if mid in self._open:
                self._closed.add(mid)
                out.append(self._open.pop(mid).final_workflow_message().to_dict())
        return out


_ACTIVE: ContextVar[Optional[DeltaStream]] = ContextVar("delta_stream", default=None)


def active_delta_stream() -> Optional[DeltaStream]:
    """The delta stream of the request this task serves, or None for the default cumulative stream."""
    return _ACTIVE.get()


@contextmanager
def delta_stream_scope() -> Iterator[DeltaStream]:
    """Run a request's workflow in delta mode. Tasks the workflow starts inside inherit it."""
    stream = DeltaStream()
    _ACTIVE.set(stream)
    try:
        yield stream
    finally:
        _ACTIVE.set(None)  # not reset(token): an async generator may be closed from another context
