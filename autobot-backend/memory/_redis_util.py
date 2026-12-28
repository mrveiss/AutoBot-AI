# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared Redis helpers for the memory subsystem — Issue #12694.

``redis_scan`` was duplicated verbatim across
``memory.transparency`` and ``memory.ownership_reassign``; both now import
from here instead of carrying their own copy.
"""

import logging
from typing import Any, List

from autobot_shared.redis_utils import decode_redis_value

logger = logging.getLogger(__name__)


async def redis_scan(redis: Any, match: str) -> List[str]:
    """Non-blocking SCAN helper — collects every key matching *match*."""
    keys: List[str] = []
    cursor = 0
    while True:
        try:
            cursor, batch = await redis.scan(cursor, match=match, count=200)
        except Exception as exc:
            logger.warning("memory._redis_util: redis scan error: %s", exc)
            break
        for k in batch:
            keys.append(decode_redis_value(k))
        if cursor == 0:
            break
    return keys


__all__ = ["redis_scan"]
