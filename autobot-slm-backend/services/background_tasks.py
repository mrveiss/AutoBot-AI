# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shutdown helper for the SLM's long-running background asyncio tasks (lifespan in ``main.py``)."""

from __future__ import annotations

import asyncio

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def cancel_and_wait(*tasks: tuple[asyncio.Task, str]) -> None:
    """Cancel every ``(task, stopped_message)`` first, then wait for each and log its message once it has stopped.

    All are cancelled before any is awaited, so a task that is slow to unwind, or that already died with an error,
    never delays or skips the others' cancellation; such an error is logged, never raised out of the shutdown.
    """
    for task, _ in tasks:
        task.cancel()
    for task, stopped_message in tasks:
        try:
            await task
        except asyncio.CancelledError:
            logger.info(stopped_message)
        except Exception:
            logger.exception("Background task failed before shutdown: %s", stopped_message)
