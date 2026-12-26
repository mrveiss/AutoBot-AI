# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Ping many hosts at the same time, with a limit on how many (#23943)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable

from autobot_shared.env_utils import env_int_clamped

# Each ping is a process of its own, hence the limit. max_v: a ping that cannot start for want of file
# descriptors counts as no answer, which would mark a reachable node offline.
PING_CONCURRENCY = env_int_clamped("AUTOBOT_NODE_PING_CONCURRENCY", 20, min_v=1, max_v=100)


async def ping_all(ping: Callable[[str], Awaitable[bool]], addresses: Iterable[str]) -> list[bool]:
    """Whether each address answered, in the order given."""
    slots = asyncio.Semaphore(PING_CONCURRENCY)

    async def _one(address: str) -> bool:
        async with slots:
            return await ping(address)

    return await asyncio.gather(*(_one(address) for address in addresses))
