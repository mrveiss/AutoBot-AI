# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One backend worker makes the daily knowledge backup, and all of them know how it ended (#24082).

Every worker has a schedule of its own and comes here at the same moment. The one that gets the lease
makes the backup and records it. The others wait for that record, and one of them takes over when the
worker that had the lease ends before it. A failed backup is recorded for the status, and one of the
workers makes it again after a pause, until it succeeds or the next one is due (#24142).
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, rearm_once
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

LEASE_KEY = "knowledge:backup:leader"
LAST_RUN_KEY = "knowledge:backup:last_run"
_DATABASE = "knowledge"
_UNREADABLE = "last-run-unreadable"

#: The pause after a failed backup before one of the workers makes it again.
RETRY_S = env_int_clamped("AUTOBOT_BACKUP_RETRY_SECONDS", 900, 60, 86400)

Backup = Callable[[], Awaitable[Dict[str, Any]]]


async def _redis() -> Any:
    redis = await get_async_redis_client(database=_DATABASE)
    if redis is None:
        raise ConnectionError("Redis is not available, so the last knowledge backup is not known")
    return redis


async def read_last_run() -> Dict[str, Any]:
    """``due``, ``at`` and ``result`` of the last daily backup of any worker; empty before the first one.

    ``result`` can be that of a failed one. A record that cannot be read counts as none, so that the
    next nightly backup replaces it.
    """
    raw = await (await _redis()).get(LAST_RUN_KEY)
    try:
        record = json.loads(decode_redis_value(raw)) if raw else {}
    except ValueError:
        record = None
    if not isinstance(record, dict):  # reported once, not each time a waiting worker looks
        message = "The record of the last knowledge backup cannot be read, so it counts as none"
        log_once(logger, logging.WARNING, _UNREADABLE, message)
        return {}
    rearm_once(logger.name, _UNREADABLE)
    return record


def _not_before(last_run: Dict[str, Any], key: str, moment: datetime) -> bool:
    try:
        return datetime.fromisoformat(last_run[key]) >= moment
    except (KeyError, TypeError, ValueError):  # no backup yet, or a record that names no moment
        return False


def _succeeded(result: Any) -> bool:
    return isinstance(result, dict) and result.get("status") == "success"


def _covers(last_run: Dict[str, Any], due: datetime) -> bool:
    """Whether *last_run* made the backup due at *due*, or one that was due later (the hour can be changed)."""
    return _succeeded(last_run.get("result")) and _not_before(last_run, "due", due)


def _just_failed(last_run: Dict[str, Any], due: datetime) -> bool:
    """Whether the backup due at *due* failed so lately that it is not tried again yet."""
    if _succeeded(last_run.get("result")) or not _not_before(last_run, "due", due):
        return False
    return _not_before(last_run, "at", datetime.now(tz=timezone.utc) - timedelta(seconds=RETRY_S))


async def _make_and_record(due: datetime, backup: Backup) -> bool:
    """Under the lease. Whether the backup is made; one that failed is recorded too, for the status."""
    last_run = await read_last_run()  # by a worker that let go of the lease just before this one got it
    if _covers(last_run, due) or _just_failed(last_run, due):
        return _covers(last_run, due)
    result = await backup()
    if asyncio.current_task().cancelling():  # a backup that is cut off can end as a failed one: leave it to the others
        raise asyncio.CancelledError
    record = {"due": due.isoformat(), "at": datetime.now(tz=timezone.utc).isoformat(), "result": result}
    try:
        await (await _redis()).set(LAST_RUN_KEY, json.dumps(record, ensure_ascii=False, default=str))
    except Exception as exc:  # not raised: this worker would make the whole backup again
        logger.error("The knowledge backup due at %s ended, but could not be recorded: %s", record["due"], exc)
    return _succeeded(result)


async def make_daily_backup(
    due: datetime, backup: Backup, lease: LeaderLease | None = None, *, make_the_first: bool = True
) -> None:
    """See that the backup due at *due* is made by one worker. Returns once it is, or after a day.

    A failed one is made again after ``RETRY_S``, by whichever worker gets the lease then. Without
    *make_the_first*, nothing is done on a system that has never made a daily backup.
    """
    lease = lease or LeaderLease(LEASE_KEY, database=_DATABASE, label="Daily knowledge backup")
    until = due + timedelta(days=1)
    while datetime.now(tz=timezone.utc) < until:
        pause = lease.poll_s
        try:
            last_run = await read_last_run()
            if _covers(last_run, due) or not (last_run or make_the_first):
                return
            if not _just_failed(last_run, due) and await lease.hold_or_refresh():
                if await lease.run_while_held(lambda: _make_and_record(due, backup)):
                    return
                logger.warning("The knowledge backup due at %s failed; it is tried again", due.isoformat())
                pause = RETRY_S  # also when the failure could not be recorded
        except Exception as exc:
            logger.warning("The knowledge backup due at %s is not made yet: %s", due.isoformat(), exc)
        left = (until - datetime.now(tz=timezone.utc)).total_seconds()  # the next one is due then
        await asyncio.sleep(max(0, min(pause, left)))
    logger.error("No worker made the knowledge backup that was due at %s within a day", due.isoformat())


async def make_up_missed_backup(due: datetime, backup: Backup, lease: LeaderLease | None = None) -> None:
    """When a worker starts: the same for the backup that was due last, which may have found no worker (#24088).

    The first daily backup of a system is left to its hour: a new install has nothing to make up.
    """
    await make_daily_backup(due, backup, lease, make_the_first=False)
