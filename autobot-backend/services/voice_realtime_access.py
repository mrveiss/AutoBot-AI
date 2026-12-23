# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may see and write which realtime voice session records (#23695).

A record's ``user_id`` is the caller who started the session, resolved by ``voice_bundle_user_id`` -- the same
resolver every route compares it with, and the one the tool audit record names.
"""

from __future__ import annotations

import heapq
from typing import Any, Callable

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_scan import REDIS_SCAN_COUNT, scan_keys
from autobot_shared.ssot_config import config
from autobot_shared.time_utils import now_utc, parse_utc_iso

logger = get_logger(__name__)


async def newest_sessions(
    redis: Any, *, pattern: str, parse: Callable[[Any, Any], Any], user_id: str | None, limit: int
) -> list[Any]:
    """The *limit* newest records of *user_id* (``None``: of everyone) among ALL stored ones.

    The owner filter and the newest-first order apply before the limit; values are read in MGET batches.
    """
    keys = await scan_keys(redis, pattern)
    newest: list[Any] = []
    for start in range(0, len(keys), REDIS_SCAN_COUNT):
        batch = keys[start : start + REDIS_SCAN_COUNT]
        records = [parse(raw, key) for key, raw in zip(batch, await redis.mget(batch))]
        matching = [r for r in records if r is not None and (user_id is None or r.user_id == user_id)]
        newest = heapq.nlargest(limit, newest + matching, key=lambda r: r.started_at)
    return newest


async def may_write_session(session_id: str, caller: str | None) -> bool:
    """Whether *caller* may end, or add usage to, the session. Never raises: telemetry must not end a call.

    A session with no record here (telemetry off, Redis down, a failed start) is allowed: there is nothing of
    anyone's to change, and the cap checks of the worker that holds it must still run. A failed Redis read with
    no local record is refused: unknown is not unowned. Callers answer a refusal exactly like an unknown session.
    """
    try:
        from services.voice_realtime_telemetry import get_voice_realtime_telemetry

        record = await get_voice_realtime_telemetry().get_session_strict(session_id)
    except Exception as exc:
        logger.warning("voice_realtime owner lookup failed session_id=%s: %s", session_id, exc)
        return False
    if record is None or (caller and record.user_id == caller):
        return True
    if record.user_id is None and _is_live(record):
        return True
    logger.warning("voice_realtime: refused a write to another user's session_id=%s caller=%s", session_id, caller)
    return False


def _is_live(record: Any) -> bool:
    """An unended record young enough to still be a call in progress.

    Sessions started before owners were recorded stay writable until they would be evicted as abandoned;
    after that an ownerless record is read-only. Nobody is ever written in as its owner.
    """
    from services.voice_realtime_telemetry import abandoned_session_max_age_s

    if record.ended_at:
        return False
    age_s = (now_utc() - parse_utc_iso(record.started_at)).total_seconds()
    return age_s < abandoned_session_max_age_s(config.misc.voice_realtime_max_seconds)
