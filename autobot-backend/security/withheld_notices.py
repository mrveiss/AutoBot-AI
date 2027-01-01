# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who to tell when the content firewall holds something back (#17820).

The firewall calls ``note_withheld``; whoever runs a turn for a person listens with ``withheld_listener``.
The listener follows the turn into its tasks, and outside a turn nothing listens. Only the kind of source and why
travel here: never the content, its address or its path. A model is told one fixed sentence, ``WITHHELD_STATUS``.
"""

import asyncio
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator

Listener = Callable[[str, str], None]

#: What a model is told in place of what it may not read: a status, never content, a source or a pattern.
WITHHELD_STATUS = "Content was withheld by content firewall and is not available to you."
FLAGGED = "flagged"  # the safety check rated it
UNCHECKED = "unchecked"  # the safety check failed, so it was never rated

_RETRIEVED = frozenset({"rag", "history"})
#: The turn's listener, and the source kinds held back in this turn so far.
_TURN: ContextVar[tuple[Listener, set[str]] | None] = ContextVar("withheld_turn", default=None)

_SOURCE_PHRASES = {
    "mcp": "a connected tool",
    "web": "a web page",
    "web_title": "a web page's title",
    "rag": "the knowledge base",
    "history": "earlier conversations",
    "file": "a file",
    "stdout": "a tool's output",
    "unknown": "an outside source",
}
_REASONS = {
    FLAGGED: "the safety check rated it as a possible attempt to instruct the assistant or to run a harmful command",
    UNCHECKED: "the safety check could not be run on it",
}


def withheld_sentence(source_kind: str, reason: str = FLAGGED) -> str:
    """The one sentence the person reads about *source_kind*."""
    phrase = _SOURCE_PHRASES.get(source_kind, _SOURCE_PHRASES["unknown"])
    return f"Content from {phrase} was held back because {_REASONS[reason]}."


def _on_its_own_thread(listener: Listener) -> Listener:
    """*listener*, handed back to the listening event loop when a check on a worker thread reports (#23752)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return listener
    thread = threading.get_ident()

    def told(source_kind: str, reason: str) -> None:
        if threading.get_ident() == thread:
            listener(source_kind, reason)
        else:  # queued before the thread's own result is, so it is told before the awaited check returns
            loop.call_soon_threadsafe(listener, source_kind, reason)

    return told


@contextmanager
def withheld_listener(listener: Listener) -> Iterator[None]:
    """Send every ``note_withheld`` of this context to *listener*."""
    token = _TURN.set((_on_its_own_thread(listener), set()))
    try:
        yield
    finally:
        _TURN.reset(token)


def note_withheld(source_kind: str, reason: str = FLAGGED) -> None:
    """Tell the current turn, if any, that content of *source_kind* was held back."""
    turn = _TURN.get()
    if turn is not None:
        listener, held = turn
        held.add(source_kind)
        listener(source_kind, reason)


def withheld_status_line() -> str:
    """The status for the prompt when retrieved context was held back this turn, so it is not read as not found."""
    turn = _TURN.get()
    return f"{WITHHELD_STATUS}\n" if turn is not None and turn[1] & _RETRIEVED else ""
