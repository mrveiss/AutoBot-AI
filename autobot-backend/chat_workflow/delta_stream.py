# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delta framing for streamed reply text (#23257).

Default stream: every chunk of a reply carries the whole text so far, cleaned again from the start, so bytes and
CPU grow as O(n^2) over a reply. A client that sends ``stream_format: "delta"`` on the message request opts into:

* ``content_mode: "delta"`` frames, each carrying only the newly settled text, with a per-message ``seq`` (1, 2, ...);
* one ``content_mode: "final"`` frame per message, carrying the full cleaned text and the next ``seq``.

A client that does not opt in gets the cumulative frames unchanged (no ``content_mode`` key). The saved reply never
comes from these frames: persistence reads the raw accumulated text, and the final frames are made after the
workflow has yielded, so they never reach it.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional

from chat_workflow.thought_markers import (
    _CLOSED_CODE_REGION_RE,
    _HANDLED_TAG_NAMES,
    _TRAILING_BACKTICK_RE,
    _blank,
    mask_code_regions,
    unwrap_invented_tags,
)

STREAM_FORMAT_DELTA = "delta"
STREAM_FORMAT_CUMULATIVE = "cumulative"
STREAM_FORMATS = frozenset({STREAM_FORMAT_DELTA, STREAM_FORMAT_CUMULATIVE})
CONTENT_MODE_DELTA = "delta"
CONTENT_MODE_FINAL = "final"

#: A bracket word the end of the text may still grow into (``[``, ``[ERR``, ``[ERROR]``, ``[/ERROR``).
_PARTIAL_TAG_RE = re.compile(r"\[/?(?:[A-Z][A-Z0-9_]{0,31})?\]?\Z")
_OPENER_RE = re.compile(r"\[([A-Z][A-Z0-9_]{1,31})\]")
_BACKTICK_RUN_RE = re.compile(r"`+")


def _hold_index(masked: str) -> int:
    """Index from which *masked* is not settled: a partial tag at its end, or an opener with no confirmed closer."""
    partial = _PARTIAL_TAG_RE.search(masked)
    limit = partial.start() if partial else len(masked)
    for opener in _OPENER_RE.finditer(masked, 0, limit):
        name = opener.group(1)
        if name not in _HANDLED_TAG_NAMES and f"[/{name}]" not in masked[opener.end() : limit]:
            return opener.start()
    return limit


def _open_code_prefix(text: str) -> str:
    """The backtick run that opens a code region still unclosed at the end of *text* (``""`` when none)."""
    closed = _CLOSED_CODE_REGION_RE.sub(_blank, text)
    if not closed.count("`") % 2:
        return ""
    tail = _TRAILING_BACKTICK_RE.search(closed)
    run = _BACKTICK_RUN_RE.match(text, tail.start()) if tail else None
    return "```" if run and len(run.group()) >= 3 else "`"


class IncrementalCleaner:
    """``unwrap_invented_tags`` over a growing text, emitting each settled piece once.

    Text that a later chunk could still rewrite (a partial tag at the end, or an opener whose closer has not
    arrived) is held back and emitted when it settles, so a tag split across chunks is never sent half-cleaned.
    A code region still open where a piece ends is carried over as a synthetic opener so the next piece is
    masked the way the whole text would be. Only the held-back tail is rescanned, so cost follows the chunk, not
    the reply. The text still held at the end is carried by the final frame.
    """

    def __init__(self) -> None:
        self._held = ""
        self._code_prefix = ""

    def feed(self, raw: str) -> str:
        """The cleaned text that *raw* settles, in order after everything fed before."""
        pending = self._held + raw
        prefix = self._code_prefix
        hold = _hold_index(mask_code_regions(prefix + pending)[len(prefix) :])
        settled = pending[:hold]
        self._held = pending[hold:]
        self._code_prefix = _open_code_prefix(prefix + settled)
        return unwrap_invented_tags(prefix + settled)[len(prefix) :]


class DeltaStream:
    """The messages of one request that are mid-stream, so each gets its final frame when it ends."""

    def __init__(self) -> None:
        self._open: Dict[str, Any] = {}

    def track(self, message: Any) -> None:
        """Record *message* (a ``StreamingMessage``) as having sent delta frames not yet closed by a final."""
        self._open[message.id] = message

    def process(self, frame: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The dicts to send for one workflow dict: final frames of the messages it ends, then the frame itself."""
        meta = frame.get("metadata") or {}
        keep = frame.get("id") if meta.get("content_mode") == CONTENT_MODE_DELTA else None
        return self._finals(keep) + [frame]

    def finish(self) -> List[Dict[str, Any]]:
        """Final frames for every message still open (the stream is over)."""
        return self._finals(None)

    def _finals(self, keep: Optional[str]) -> List[Dict[str, Any]]:
        ended = [mid for mid in self._open if mid != keep]
        return [self._open.pop(mid).final_workflow_message().to_dict() for mid in ended]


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
