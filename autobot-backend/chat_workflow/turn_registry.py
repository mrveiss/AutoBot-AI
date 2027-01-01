# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat turns running in this process (#17273, #16805): what is known about each and what that decides.

``turn_control`` starts, cancels and tears turns down; this module holds their record and answers about it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict

from .thread_slot import Slot

REASON_DISCONNECT = "client_disconnect"
REASON_CLIENT_CANCEL = "client_cancel"
REASON_TIMEOUT = "timeout"
REASON_ERROR = "error"
REASON_BUSY = "thread_busy"
BUSY_TEXT = (
    "This message was not worked on: an earlier action in this chat is still running or waits for your approval. "
    "Your message is saved; send it again when that has finished."
)
BUSY_RESUME_TEXT = (
    "Your decision was not applied: an earlier action in this chat is still running. Decide again when it has finished."
)
NOT_APPLIED_TEXT = "Your decision was not applied: the reply was stopped before it started. You can decide again."
STILL_RUNNING_TEXT = "An action that had begun is still running. Its result is added to the chat when it ends."
#: The key the chat page translates each text by; the English text is the fallback.
I18N_KEYS = {
    BUSY_TEXT: "chat.turn.busy",
    BUSY_RESUME_TEXT: "chat.turn.busyResume",
    NOT_APPLIED_TEXT: "chat.turn.notApplied",
    STILL_RUNNING_TEXT: "chat.turn.stillRunning",
}


def notice(kind: str, text: str) -> Dict[str, Any]:
    """An event telling the client how a turn ended."""
    return {"type": kind, "content": text, "metadata": {"i18n_key": I18N_KEYS[text]}}


@dataclass
class _Turn:
    """One running turn: its task and why it was (or will be) cancelled."""

    session_id: str
    task: "asyncio.Task[None] | None" = None
    reason: str = REASON_DISCONNECT
    #: Stores what the turn ran when it ends unfinished (#22018); takes the ending's reason.
    on_unfinished: "Callable[[str], Awaitable[None]] | None" = None
    #: Who sent the request and when it was accepted (``turn_marks.TurnClaim``); 0 and "" without a claim.
    order: int = 0
    user: str = ""
    started: bool = False  # the body ran, so there may be a checkpoint of this turn to drop
    stored: bool = False  # persist_conversation wrote the turn: nothing is unfinished
    user_message_stored: bool = False
    awaiting_approval: bool = False
    listening: asyncio.Event = field(default_factory=asyncio.Event)  # the cancel bus hears this turn
    entered: "asyncio.Event | None" = None  # set by the task's first step: a cancel before it would run no teardown
    ending: bool = False  # the teardown runs: never cancelled again
    turn_id: str = ""  # the id this turn's checkpoint carries, once it has one
    writes: list = field(default_factory=list)  # a line per write finished since the last checkpoint
    strays: list = field(default_factory=list)  # (future, what): writes still running past the limit
    unshown: "Callable[[], Awaitable[Any]] | None" = None  # withdraws an approval whose card was never built
    owns: "Callable[[], Awaitable[bool]] | None" = None  # is the thread's checkpoint this turn's to drop
    on_late: "Callable[[str], Awaitable[None]] | None" = None  # stores a line about a stray write
    not_begun: bool = False  # the graph was not asked yet: its checkpoint holds nothing of this turn
    not_begun_text: str = ""  # said to the client when the turn ends that way
    busy_text: str = BUSY_TEXT
    slot: "Slot | None" = None  # this turn's hold on the chat's thread

    @property
    def begun(self) -> bool:
        return self.started and not self.not_begun

    def __post_init__(self) -> None:
        self.slot = self.slot or Slot(self.session_id)


@dataclass
class _Registry:
    turns: Dict[str, list] = field(default_factory=dict)

    def add(self, turn: _Turn) -> None:
        self.turns.setdefault(turn.session_id, []).append(turn)

    def remove(self, turn: _Turn) -> None:
        live = self.turns.get(turn.session_id, [])
        if turn in live:
            live.remove(turn)
        if not live:
            self.turns.pop(turn.session_id, None)


_REGISTRY = _Registry()


def has_active_turn(session_id: str) -> bool:
    """True while a graph turn for *session_id* is running in this process."""
    return bool(_REGISTRY.turns.get(session_id))


def _superseded_by(turn: _Turn, before: int, user: str) -> bool:
    """An earlier turn of the same user; one waiting for an approval is kept."""
    return bool(user) and turn.user == user and turn.order < before and not turn.awaiting_approval


def _local_busy(turn: _Turn) -> bool:
    """Another turn of this process may still write: one that runs, or one that is still being torn down."""
    for other in _REGISTRY.turns.get(turn.session_id, []):
        if other is turn:
            continue
        live = other.task is not None and not other.task.done()
        # A decision sent before this request goes first: it answers what the thread is paused on.
        earlier_decision = other.awaiting_approval and other.order < turn.order
        if other.strays or (live and (other.started or other.ending or earlier_decision or other.task.cancelling())):
            return True
    return False


def is_finishing(session_id: str) -> bool:
    """A turn of this process was stopped and has not ended yet."""
    turns = _REGISTRY.turns.get(session_id, [])
    stopping = [t for t in turns if t.task is not None and not t.task.done() and (t.ending or t.task.cancelling())]
    return bool(stopping) or any(t.strays for t in turns)
