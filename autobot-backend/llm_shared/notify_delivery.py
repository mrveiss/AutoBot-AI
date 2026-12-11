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
    """Per-attempt record of whether its one terminal event has begun delivery."""

    __slots__ = ("terminal_started",)

    def __init__(self) -> None:
        self.terminal_started = False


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


async def deliver(notify: Awaitable[None]) -> bool:
    """Run one delivery to completion even if the caller is cancelled.

    Returns True when the caller was cancelled meanwhile, after the delivery finished (or the grace lapsed);
    the caller must then raise CancelledError itself. A delivery that cancelled ITSELF is not the caller
    being cancelled: it is logged and the caller carries on.
    """
    task = asyncio.ensure_future(notify)
    try:
        await asyncio.shield(task)
        return False
    except asyncio.CancelledError:
        if task.cancelled():
            return _self_cancel_outcome()
        await _wait_out_cancellation(task)
        return True


async def deliver_terminal(attempt: AttemptState, notify: Awaitable[None]) -> None:
    """Deliver the attempt's one terminal event; re-raise a cancellation that arrived meanwhile."""
    attempt.terminal_started = True
    if await deliver(notify):
        raise asyncio.CancelledError
