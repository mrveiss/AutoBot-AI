# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Cancellation-safe observer delivery with one terminal event per attempt (#23031, #21929).

Observer notification is awaited inline. Each delivery runs as its own task behind ``asyncio.shield``, the
guarantee the old fire-and-forget tasks gave: a caller cancelled mid-delivery does not tear it half-way.
"""

from __future__ import annotations

import asyncio
from typing import Awaitable

from autobot_shared.async_compat import retain_task
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

# How long a cancelled caller waits for a delivery already under way (it finishes regardless); past this the
# caller moves on rather than hang behind a stuck observer. LLM_NOTIFY_CANCEL_GRACE_S, seconds, 0-300.
# (Like the other LLM_* tunables in admission.py it is read here only: the env-vars-documented hook covers
# AUTOBOT_* names, so this one is documented at its definition.)
NOTIFY_CANCEL_GRACE_S: float = env_float_clamped("LLM_NOTIFY_CANCEL_GRACE_S", 5.0, 0.0, 300.0)

# Deliveries the caller stopped waiting for. Held so they are not garbage-collected mid-flight and so a late
# failure is logged. Deliberately not fire_and_forget/_BACKGROUND_TASKS: those are the #23031 leak guard's set.
_UNWATCHED_DELIVERIES: set[asyncio.Task] = set()
_UNWATCHED_LABEL = "observer delivery after its caller stopped waiting"


def pending_unwatched() -> frozenset[asyncio.Task]:
    """Snapshot of the deliveries still running with nobody waiting on them."""
    return frozenset(_UNWATCHED_DELIVERIES)


class AttemptState:
    """Per-attempt record: whether its one terminal event has begun, and its last delivery task.

    ``last`` chains the attempt's deliveries: each one waits for the one before it, so the terminal
    never starts before the start finishes, even after the caller stopped waiting (#23031).
    """

    __slots__ = ("terminal_started", "last")

    def __init__(self) -> None:
        self.terminal_started = False
        self.last: asyncio.Task | None = None


def _keep_unwatched(task: asyncio.Task) -> None:
    retain_task(task, _UNWATCHED_DELIVERIES, label=_UNWATCHED_LABEL)


async def _await_grace(task: asyncio.Task) -> None:
    """Wait up to the grace period for *task*; it keeps running if this is interrupted."""
    await asyncio.wait_for(asyncio.shield(task), NOTIFY_CANCEL_GRACE_S)


async def _wait_out_cancellation(task: asyncio.Task) -> None:
    """The caller was cancelled mid-delivery: give the delivery its grace period, then move on."""
    try:
        await _await_grace(task)
    except asyncio.TimeoutError:
        _keep_unwatched(task)
        logger.warning("observer delivery still running after %ss grace; not waiting for it", NOTIFY_CANCEL_GRACE_S)
    except asyncio.CancelledError:
        if task.cancelled():
            logger.warning("observer delivery was cancelled itself during the grace wait")
        else:
            _keep_unwatched(task)
            logger.warning("caller cancelled again during the grace wait; delivery continues unwatched")
    except Exception:
        logger.exception("observer delivery failed after cancellation")


def _self_cancel_outcome() -> bool:
    """The delivery cancelled itself: True only if a caller cancel raced in (it must still propagate)."""
    current = asyncio.current_task()
    if current is not None and current.cancelling() > 0:
        logger.warning("observer delivery cancelled itself while its caller was also cancelled")
        return True
    logger.warning("observer delivery cancelled itself; the caller was not cancelled")
    return False


async def _after(prev: asyncio.Task | None, notify: Awaitable[None]) -> None:
    """Run *notify* once *prev* is over; prev's failure or cancellation is its own business."""
    awaited = False
    try:
        if prev is not None and not prev.done():
            # wait() does not cancel prev if this task is cancelled, and never raises prev's outcome
            await asyncio.wait({prev})
        awaited = True
        await notify
    finally:
        if not awaited and hasattr(notify, "close"):
            notify.close()  # cancelled while waiting on prev: never silently drop an un-run coroutine


def _start_delivery(notify: Awaitable[None], attempt: AttemptState | None) -> asyncio.Task:
    """Schedule *notify* behind the attempt's previous delivery and record it as the new last one."""
    task = asyncio.ensure_future(_after(attempt.last if attempt is not None else None, notify))
    if attempt is not None:
        attempt.last = task
    return task


async def deliver(notify: Awaitable[None], attempt: AttemptState | None = None, *, cancelled: bool = False) -> bool:
    """Run one delivery to completion even if the caller is cancelled.

    With *attempt*, the delivery starts only after the attempt's previous one has ended (ordering).
    *cancelled* says the caller is already handling a cancellation: it waits at most the grace period
    at once, an unfinished delivery is retained, and the result is True. If the attempt's previous delivery is
    still unfinished the new one cannot start yet: it is retained without waiting, so one grace is the most a
    cancelled caller ever spends.

    Returns True when the caller was cancelled meanwhile, after the delivery finished (or the grace lapsed);
    the caller must then raise CancelledError itself. A delivery that cancelled ITSELF is not the caller
    being cancelled: it is logged and the caller carries on.
    """
    start_unfinished = attempt is not None and attempt.last is not None and not attempt.last.done()
    task = _start_delivery(notify, attempt)
    if cancelled and start_unfinished:
        _keep_unwatched(task)  # chained behind the unfinished start: waiting would not help, leave at once
        return True
    if cancelled:
        await _wait_out_cancellation(task)
        return True
    try:
        await asyncio.shield(task)
        return False
    except asyncio.CancelledError:
        if task.cancelled():
            return _self_cancel_outcome()
        await _wait_out_cancellation(task)
        return True


async def deliver_terminal(attempt: AttemptState, notify: Awaitable[None], *, cancelled: bool = False) -> None:
    """Deliver the attempt's one terminal event; re-raise a cancellation that arrived meanwhile.

    *cancelled*: the caller's cancellation is already caught, so the wait is bounded by the grace period.
    """
    attempt.terminal_started = True
    if await deliver(notify, attempt, cancelled=cancelled):
        raise asyncio.CancelledError
