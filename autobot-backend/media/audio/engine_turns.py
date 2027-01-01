# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who gets the one speech engine next (#24558).

A piece of a longer recording lets the other waiting calls (a live turn) go first. So that it is not held back for
ever, it goes after ``AUTOBOT_WHISPER_TURNS_BEFORE_PIECE`` of them. The engine lock itself stays with
:mod:`media.audio.pipeline`; callers are plain threads, so the order is kept with a ``threading.Condition``.
"""

import contextlib
import threading
from contextvars import ContextVar
from typing import Callable, Iterator

from autobot_shared.env_registry import env

_is_piece: ContextVar[bool] = ContextVar("speech_piece", default=False)
_changed = threading.Condition()
_pieces = 0  # pieces waiting for the engine
_others = 0  # other calls waiting for it
_passed = 0  # other calls that got the engine while a piece waited
_last_piece = 0  # thread of the piece that had the engine last: another waiting recording goes before it


@contextlib.contextmanager
def as_piece() -> Iterator[None]:
    """Mark the calls made in this block as pieces of a longer recording."""
    token = _is_piece.set(True)
    try:
        yield
    finally:
        _is_piece.reset(token)


def _may_take(piece: bool) -> bool:
    owed = _pieces > 0 and _passed >= env("AUTOBOT_WHISPER_TURNS_BEFORE_PIECE")
    if not piece:
        return not owed
    if _pieces > 1 and _last_piece == threading.get_ident():
        return False
    return owed or not _others


def _waiting(piece: bool, change: int) -> None:
    """Count a caller in or out; the caller holds ``_changed``."""
    global _pieces, _others, _passed  # noqa: PLW0603
    if piece:
        _pieces += change
    else:
        _others += change
    if not _pieces:
        _passed = 0
    _changed.notify_all()


def _took(piece: bool) -> None:
    global _passed, _last_piece  # noqa: PLW0603
    if piece:
        _passed, _last_piece = 0, threading.get_ident()
    else:
        _passed += 1


def take(lock: threading.Lock, poll_seconds: float, give_up: Callable[[], bool]) -> bool:
    """Acquire *lock* when it is this caller's turn; False when *give_up* says the wait is pointless."""
    piece = _is_piece.get()
    with _changed:
        _waiting(piece, 1)
        try:
            while not (_may_take(piece) and lock.acquire(blocking=False)):
                _changed.wait(poll_seconds)
                if give_up():
                    return False
            _took(piece)
            return True
        finally:
            _waiting(piece, -1)


def give_back(lock: threading.Lock) -> None:
    """Release *lock* and let the waiting calls look again."""
    lock.release()
    with _changed:
        _changed.notify_all()
