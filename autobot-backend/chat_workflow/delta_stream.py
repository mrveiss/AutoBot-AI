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
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from autobot_shared.env_utils import env_int
from chat_workflow.thought_markers import (
    _CLOSED_CODE_REGION_RE,
    _INVENTED_PAIR_RE,
    mask_code_regions,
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
_CODE_OPEN_RE = re.compile(r"`+|~~~")
_PARTIAL_FENCE_RE = re.compile(r"~{1,2}\Z")  # the start of a ``~~~`` fence

Hold = Tuple[int, int]  # (index the text is not settled from, length of the token that blocks it)


def _region_is_stable(opening: str, region: Optional[re.Match]) -> bool:
    """True when no later text can re-tokenise the code region that opens with *opening*.

    The closed-region regex tries fence, double, then single span at each position, so a run of two or more
    backticks matched by a lower-priority alternative (an empty double span) turns into a longer region once
    its closer arrives; a run with no region at all may be closed later.
    """
    if region is None:
        return False
    if opening[0] == "~" or len(opening) == 1:
        return True
    return len(region.group()) >= (4 if len(opening) == 2 else 6)  # 6: a fence, not an empty double span


def _code_hold(raw: str) -> Optional[Hold]:
    """Where the first code span or fence a later chunk could still re-tokenise or close begins in *raw*."""
    pos = 0
    while opening := _CODE_OPEN_RE.search(raw, pos):
        region = _CLOSED_CODE_REGION_RE.match(raw, opening.start())
        if not _region_is_stable(opening.group(), region):
            return opening.start(), len(opening.group())
        pos = region.end()
    return None


def _unresolved_hold(masked: str, limit: int) -> Optional[Hold]:
    """The first tag construct in ``masked[:limit]`` a later chunk could still change, or None.

    Either an opener outside every pair (its closer may yet arrive), or, when the text ends at *limit* with no
    token after it, a pair ending there (the next character may be ``(`` or ``:``, which cancels the pair).
    """
    examined = masked[:limit]
    spans = [(m.start(), m.end()) for m in _INVENTED_PAIR_RE.finditer(examined)]
    holds: List[Hold] = []
    if limit == len(masked) and spans and spans[-1][1] == limit:
        holds.append((spans[-1][0], len(_OPENER_RE.match(examined, spans[-1][0]).group())))
    for opener in _OPENER_RE.finditer(examined):
        if not any(start <= opener.start() < end for start, end in spans):
            holds.append((opener.start(), opener.end() - opener.start()))
            break
    return min(holds) if holds else None


def hold_point(raw: str) -> Hold:
    """``(cut, token length)``: ``raw[:cut]`` is settled (no construct crosses the cut), the rest is held.

    ``cut == len(raw)`` means everything is settled (token length 0). A construct is a code span or fence still
    open, a partial tag at the end, an opener with no confirmed closer, or a pair ending at the very end.
    """
    masked = mask_code_regions(raw)
    holds: List[Hold] = [h for h in (_code_hold(raw),) if h]
    for partial in (_PARTIAL_TAG_RE.search(masked), _PARTIAL_FENCE_RE.search(masked)):
        if partial:
            holds.append((partial.start(), len(partial.group())))
    limit = min([h[0] for h in holds] + [len(raw)])
    if unresolved := _unresolved_hold(masked, limit):
        holds.append(unresolved)
    return min(holds) if holds else (len(raw), 0)


class IncrementalCleaner:
    """``unwrap_invented_tags`` over a growing text, emitting each settled piece once.

    Each feed re-analyses only the held-back raw tail plus the new chunk, cuts at the first construct that crosses
    the end (see ``hold_point``), emits the cleaned settled prefix and keeps the raw tail verbatim. No construct
    crosses a cut, so cleaning the prefix and the tail separately composes: ``"".join(feeds) + remainder()`` equals
    ``unwrap_invented_tags`` of everything fed. A tail longer than ``HOLD_MAX_CHARS`` releases its blocking token as
    literal (deltas then stop being exact; the final frame is authoritative), which bounds the work per chunk.
    """

    def __init__(self) -> None:
        self._held = ""

    def feed(self, raw: str) -> str:
        """The cleaned text that *raw* settles, in order after everything fed before."""
        text, out = self._held + raw, []
        cut, token = hold_point(text)
        while token and len(text) - cut > HOLD_MAX_CHARS:
            out += [unwrap_invented_tags(text[:cut]), text[cut : cut + token]]
            text = text[cut + token :]
            cut, token = hold_point(text)
        out.append(unwrap_invented_tags(text[:cut]))
        self._held = text[cut:]
        return "".join(out)

    def remainder(self) -> str:
        """The cleaned held-back tail: what the end of the stream still owes (the final frame carries it)."""
        return unwrap_invented_tags(self._held)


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
