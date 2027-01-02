# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who owns an automation workflow, for the processes that do not hold it (#24508).

Workflows live in one process's memory. The channel rule of ``workflow:{id}`` can be asked on
another process, so the holding process records the owner's principal id, and nothing else, with
the lifetime of the channel's replay window. It writes it when the workflow is created, again with
each live event, and renews it for as long as it holds the workflow, however long nothing happens.
An empty value means the workflow has no owner: administrators only.
"""

import time
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_constants import TTL_1_MINUTE
from constants.event_stream_constants import CHANNEL_STREAM_TTL_SECONDS

logger = get_logger(__name__)

OWNER_KEY_PREFIX = "autobot:workflow:owner:"
# Often enough that a record lost with Redis' memory is soon written again.
_RENEW_SECONDS = min(CHANNEL_STREAM_TTL_SECONDS / 4, TTL_1_MINUTE)


async def record_workflow_owner(workflow_id: str, owner_id: str | None) -> None:
    """Record *owner_id* for *workflow_id*. A failure leaves other processes refusing the owner."""
    try:
        redis = await get_async_redis_client(database="main")
        if redis is not None:
            await redis.set(OWNER_KEY_PREFIX + workflow_id, owner_id or "", ex=CHANNEL_STREAM_TTL_SECONDS)
    except Exception as exc:
        logger.warning("Recording the owner of workflow %s failed: %s", workflow_id, type(exc).__name__)


async def record_workflow_owners(owners: dict[str, str | None]) -> None:
    """:func:`record_workflow_owner` for each of *owners*, in one round trip."""
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            return
        pipe = redis.pipeline(transaction=False)
        for workflow_id, owner_id in owners.items():
            pipe.set(OWNER_KEY_PREFIX + workflow_id, owner_id or "", ex=CHANNEL_STREAM_TTL_SECONDS)
        await pipe.execute()
    except Exception as exc:
        logger.warning("Renewing %d workflow owner records failed: %s", len(owners), type(exc).__name__)


async def recorded_workflow_owner(workflow_id: str) -> str | None:
    """The recorded owner (``""``: none), or ``None`` when there is no record. Raises if unreadable."""
    redis = await get_async_redis_client(database="main")
    if redis is None:
        return None
    return decode_redis_value(await redis.get(OWNER_KEY_PREFIX + workflow_id))


class OwnerRecordRenewal:
    """Writes the records of the workflows *manager* holds again, before they run out."""

    def __init__(self, manager: Any) -> None:
        self._manager = manager
        self._due = 0.0

    async def renew(self) -> None:
        """Called after each ping of the relay's subscription; does nothing until the next renewal is due."""
        if time.monotonic() < self._due:
            return
        self._due = time.monotonic() + _RENEW_SECONDS
        held = [*self._manager.completed_workflows.values(), *self._manager.active_workflows.values()]
        await record_workflow_owners({workflow.workflow_id: workflow.owner_id for workflow in held})
