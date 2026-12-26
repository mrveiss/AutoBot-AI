# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who to tell when the content firewall holds something back (#17820).

The firewall calls ``note_withheld``; whoever runs a turn for a person listens with ``withheld_listener``.
The listener follows the turn into its tasks, and outside a turn nothing listens. Only the kind of source
travels here: never the content, its address or its path.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator

Listener = Callable[[str], None]

_LISTENER: ContextVar[Listener | None] = ContextVar("withheld_listener", default=None)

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


def withheld_sentence(source_kind: str) -> str:
    """The one sentence the person reads about *source_kind*."""
    phrase = _SOURCE_PHRASES.get(source_kind, _SOURCE_PHRASES["unknown"])
    return (
        f"Content from {phrase} was held back because the safety check rated it as a possible attempt "
        "to instruct the assistant or to run a harmful command."
    )


@contextmanager
def withheld_listener(listener: Listener) -> Iterator[None]:
    """Send every ``note_withheld`` of this context to *listener*."""
    token = _LISTENER.set(listener)
    try:
        yield
    finally:
        _LISTENER.reset(token)


def note_withheld(source_kind: str) -> None:
    """Tell the current listener, if any, that content of *source_kind* was held back."""
    listener = _LISTENER.get()
    if listener is not None:
        listener(source_kind)
