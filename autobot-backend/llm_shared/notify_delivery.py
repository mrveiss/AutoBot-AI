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
import os
from typing import Awaitable

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

# How long a cancelled caller waits for a delivery already under way (it finishes regardless); past this the
# caller moves on rather than hang behind a stuck observer.
NOTIFY_CANCEL_GRACE_S = float(os.getenv("LLM_NOTIFY_CANCEL_GRACE_S", "5"))


class AttemptState:
    """Per-attempt record of whether its one terminal event has begun delivery."""

    __slots__ = ("terminal_started",)

    def __init__(self) -> None:
        self.terminal_started = False


async def deliver(notify: Awaitable[None]) -> bool:
    """Run one delivery to completion even if the caller is cancelled.

    Returns True when the caller was cancelled meanwhile, after the delivery finished (or the grace lapsed);
    the caller must then raise CancelledError itself.
    """
    task = asyncio.ensure_future(notify)
    try:
        await asyncio.shield(task)
        return False
    except asyncio.CancelledError:
        try:
            await asyncio.wait_for(asyncio.shield(task), NOTIFY_CANCEL_GRACE_S)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            logger.warning("observer delivery still running after cancellation; not waiting for it")
        except Exception:
            logger.exception("observer delivery failed after cancellation")
        return True


async def deliver_terminal(attempt: AttemptState, notify: Awaitable[None]) -> None:
    """Deliver the attempt's one terminal event; re-raise a cancellation that arrived meanwhile."""
    attempt.terminal_started = True
    if await deliver(notify):
        raise asyncio.CancelledError
