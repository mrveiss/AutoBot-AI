# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may claim which member of ``llc:heartbeat:schedule`` (#19189).

One sorted set holds two kinds of member: a bare agent id (owned by
``LLCHeartbeatScheduler``) and ``routine:<uuid>`` (owned by ``RoutineScheduler``).
Both pollers read every due member and ``ZREM`` it before looking at what it is,
so whichever poller ticked first claimed the other's entry and then did nothing
with it: ``RoutineScheduler`` ignores a member without the ``routine:`` prefix,
and the heartbeat poller finds no agent row for ``routine:<uuid>``. The claimed
member is gone from the set and nothing re-adds it -- an enabled agent that
never fires again until the next restart, with no log line, which is exactly
the "set holds one routine and no CEO" observation. Each poller now filters the
due list to its own members *before* it claims anything.
"""

import time
from typing import Any, Awaitable, Callable, Iterable, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value

from ..health.heartbeat_tick import LAST_TICK_KEY

logger = get_logger(__name__)

ROUTINE_MEMBER_PREFIX = "routine:"


async def record_tick(redis: Any) -> None:
    """Stamp ``LAST_TICK_KEY`` with the epoch of this poll so the health probe can read the lag (#22824)."""
    try:
        await redis.set(LAST_TICK_KEY, time.time())
    except Exception:
        logger.debug("Could not record %s", LAST_TICK_KEY, exc_info=True)


def _is_routine_member(member: Any) -> bool:
    text = decode_redis_value(member)
    return text.startswith(ROUTINE_MEMBER_PREFIX)


def routine_due_members(due: Iterable[Any]) -> List[Any]:
    """The due members ``RoutineScheduler`` owns."""
    return [m for m in due if _is_routine_member(m)]


def agent_due_members(due: Iterable[Any]) -> List[Any]:
    """The due members ``LLCHeartbeatScheduler`` owns (everything that is not a routine)."""
    return [m for m in due if not _is_routine_member(m)]


async def drop_unschedulable_member(redis: Any, key: str, member: str, agent: Any) -> None:
    """Remove a due agent that cannot be woken, and say which of the two reasons it was.

    The removal was always silent, which made "dropped on purpose" and "lost" the same
    observation from the set. ``agent`` is the resolved row, or None when there is none.
    """
    await redis.zrem(key, member)
    reason = "no heartbeat-enabled agent row" if agent is None else "empty heartbeat cron"
    logger.warning("Heartbeat agent %s removed from the schedule: %s", member, reason)


async def reschedule_after_start(
    kind: str, reschedule: Callable[..., Awaitable[None]], member_id: Any, *args: Any, **kwargs: Any
) -> None:
    """Re-insert a member whose run has ALREADY started; a failure is logged, never raised (#20117).

    The caller's retry path re-queues the member, which would start a second run for work
    that is already running. The schedule reconciler restores the missing member within one
    interval instead. ``reschedule(member_id, *args, **kwargs)`` is awaited. One rule for
    ``LLCHeartbeatScheduler`` and ``RoutineScheduler``; cancellation is not an ``Exception``
    and still propagates.
    """
    try:
        await reschedule(member_id, *args, **kwargs)
    except Exception as exc:
        logger.error(
            "%s %s ran but rescheduling failed (%s); the reconciler will restore it",
            kind,
            member_id,
            exc,
            exc_info=True,
        )
