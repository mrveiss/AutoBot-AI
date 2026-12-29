# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Finish the ``fire_and_forget`` work a test started, before the test returns (#23031)."""

from __future__ import annotations

import asyncio

from autobot_shared.async_compat import pending_background_tasks

_DEADLINE_S = 10.0


async def finish_background_tasks() -> None:
    """Await every retained task of the running loop. Work that does not end in time fails the test."""
    loop = asyncio.get_running_loop()
    mine = [task for task in pending_background_tasks() if task.get_loop() is loop]
    await asyncio.wait_for(asyncio.gather(*mine), timeout=_DEADLINE_S)
