# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shutdown helper for the SLM's long-running background asyncio tasks (lifespan in ``main.py``)."""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)


async def cancel_and_wait(task: asyncio.Task, stopped_message: str) -> None:
    """Cancel *task*, wait for it to finish and log *stopped_message* once it has stopped."""
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        logger.info(stopped_message)
