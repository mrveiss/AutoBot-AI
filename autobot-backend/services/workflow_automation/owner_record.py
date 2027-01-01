# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who owns an automation workflow, for the processes that do not hold it (#24508).

Workflows live in one process's memory. The channel rule of ``workflow:{id}`` can be asked on
another process, so the holding process records the owner's principal id, and nothing else, for as
long as the channel's replay window lives. It writes it when the workflow is created and again with
each live event. An empty value means the workflow has no owner: administrators only.
"""

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from constants.event_stream_constants import CHANNEL_STREAM_TTL_SECONDS

logger = get_logger(__name__)

OWNER_KEY_PREFIX = "autobot:workflow:owner:"


async def record_workflow_owner(workflow_id: str, owner_id: str | None) -> None:
    """Record *owner_id* for *workflow_id*. A failure leaves other processes refusing the owner."""
    try:
        redis = await get_async_redis_client(database="main")
        if redis is not None:
            await redis.set(OWNER_KEY_PREFIX + workflow_id, owner_id or "", ex=CHANNEL_STREAM_TTL_SECONDS)
    except Exception as exc:
        logger.warning("Recording the owner of workflow %s failed: %s", workflow_id, type(exc).__name__)


async def recorded_workflow_owner(workflow_id: str) -> str | None:
    """The recorded owner (``""``: none), or ``None`` when there is no record. Raises if unreadable."""
    redis = await get_async_redis_client(database="main")
    if redis is None:
        return None
    return decode_redis_value(await redis.get(OWNER_KEY_PREFIX + workflow_id))
