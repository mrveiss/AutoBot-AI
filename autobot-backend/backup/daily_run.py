# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One backend worker makes the daily knowledge backup, and all of them know how it ended (#24082).

Every worker has a schedule of its own and comes here at the same moment. The one that gets the lease
makes the backup and records it. The others wait for that record, and one of them takes over when the
worker that had the lease ends before it.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict

from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

LEASE_KEY = "knowledge:backup:leader"
LAST_RUN_KEY = "knowledge:backup:last_run"
_DATABASE = "knowledge"

Backup = Callable[[], Awaitable[Dict[str, Any]]]


async def _redis() -> Any:
    redis = await get_async_redis_client(database=_DATABASE)
    if redis is None:
        raise ConnectionError("Redis is not available, so the last knowledge backup is not known")
    return redis


async def read_last_run() -> Dict[str, Any]:
    """``due``, ``at`` and ``result`` of the last daily backup of any worker; empty before the first one."""
    raw = await (await _redis()).get(LAST_RUN_KEY)
    return json.loads(decode_redis_value(raw)) if raw else {}


async def _is_made(due: datetime) -> bool:
    return (await read_last_run()).get("due") == due.isoformat()


async def _make_and_record(due: datetime, backup: Backup) -> None:
    """Under the lease. A failed backup is recorded too: the next one is due a day later."""
    if await _is_made(due):  # by a worker that let go of the lease just before this one got it
        return
    result = await backup()
    if asyncio.current_task().cancelling():  # a backup that is cut off can end as a failed one: leave it to the others
        raise asyncio.CancelledError
    record = {"due": due.isoformat(), "at": datetime.now(tz=timezone.utc).isoformat(), "result": result}
    try:
        await (await _redis()).set(LAST_RUN_KEY, json.dumps(record, ensure_ascii=False, default=str))
    except Exception as exc:  # not raised: this worker would make the whole backup again
        logger.error("The knowledge backup due at %s ended, but could not be recorded: %s", record["due"], exc)


async def make_daily_backup(due: datetime, backup: Backup, lease: LeaderLease | None = None) -> None:
    """See that the backup due at *due* is made by one worker. Returns once it is, or after a day."""
    lease = lease or LeaderLease(LEASE_KEY, database=_DATABASE, label="Daily knowledge backup")
    until = due + timedelta(days=1)
    while datetime.now(tz=timezone.utc) < until:
        try:
            if await _is_made(due):
                return
            if await lease.hold_or_refresh():
                await lease.run_while_held(lambda: _make_and_record(due, backup))
                return
        except Exception as exc:
            logger.warning("The knowledge backup due at %s is not made yet: %s", due.isoformat(), exc)
        await asyncio.sleep(lease.poll_s)
    logger.error("No worker made the knowledge backup that was due at %s", due.isoformat())
