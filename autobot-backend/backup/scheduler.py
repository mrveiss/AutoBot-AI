# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Knowledge-base daily backup scheduler (Issue #3294).

Runs a background asyncio task in every backend worker that wakes once per day at the
configured UTC hour. One of the workers then calls KnowledgeBase.create_backup(), and
all of them report its result (backup/daily_run.py, #24082). A backup that was due while no
worker ran is made up when the workers start (#24088).  Referenced in:
  - initialization/lifespan.py::_init_backup_scheduler
  - api/system.py::get_backup_status
  - services/scheduler_registry.py (registry entry)

Configuration:
  AUTOBOT_BACKUP_SCHEDULE_HOUR  int 0-23, default 2 (02:00 UTC)
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from backup.daily_run import make_daily_backup, make_up_missed_backup, read_last_run

logger = get_logger(__name__)

_DEFAULT_SCHEDULE_HOUR = 2


def _schedule_hour_from_env() -> int:
    raw = os.environ.get("AUTOBOT_BACKUP_SCHEDULE_HOUR", str(_DEFAULT_SCHEDULE_HOUR))
    try:
        hour = int(raw)
    except ValueError:
        logger.warning(
            "AUTOBOT_BACKUP_SCHEDULE_HOUR=%r is not an integer; using default %d",
            raw,
            _DEFAULT_SCHEDULE_HOUR,
        )
        return _DEFAULT_SCHEDULE_HOUR
    if not 0 <= hour <= 23:
        logger.warning(
            "AUTOBOT_BACKUP_SCHEDULE_HOUR=%d out of range 0-23; using default %d",
            hour,
            _DEFAULT_SCHEDULE_HOUR,
        )
        return _DEFAULT_SCHEDULE_HOUR
    return hour


class BackupScheduler:
    """Daily knowledge-base backup scheduler.

    Usage::
        scheduler = BackupScheduler()
        await scheduler.start()
        ...
        await scheduler.stop()
    """

    def __init__(self) -> None:
        self._schedule_hour: int = _schedule_hour_from_env()
        self._task: asyncio.Task | None = None
        self._running = False

    def _alive(self) -> bool:
        """Whether the loop runs. The task, not the flag: the flag stays set when the loop dies (#24077)."""
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self._alive():
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="backup-scheduler")
        logger.info("BackupScheduler started (daily at %02d:00 UTC)", self._schedule_hour)

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("BackupScheduler stopped")

    async def get_status(self) -> Dict[str, Any]:
        """This worker's schedule, and the last daily backup, whichever worker made it."""
        last = await read_last_run()
        next_run = _next_run(datetime.now(tz=timezone.utc), self._schedule_hour)
        return {
            "status": "running" if self._alive() else "stopped",
            "schedule_hour_utc": self._schedule_hour,
            "last_backup_at": last.get("at"),
            "last_backup_result": last.get("result"),
            "next_run_at": next_run.isoformat(),
        }

    async def _loop(self) -> None:
        due = _next_run(datetime.now(tz=timezone.utc), self._schedule_hour)
        await make_up_missed_backup(due - timedelta(days=1), self._run_backup)
        while self._running:
            seconds_until = max((due - datetime.now(tz=timezone.utc)).total_seconds(), 1.0)
            logger.debug("BackupScheduler sleeping %.0f s until %02d:00 UTC", seconds_until, self._schedule_hour)
            try:
                await asyncio.sleep(seconds_until)
            except asyncio.CancelledError:
                return
            if not self._running:
                return
            await make_daily_backup(due, self._run_backup)
            due = _next_run(due, self._schedule_hour)  # not after now: the wait for a backup can last a day

    async def _run_backup(self) -> Dict[str, Any]:
        logger.info("BackupScheduler: starting scheduled knowledge-base backup")
        try:
            from knowledge._composed import get_knowledge_base

            kb = await get_knowledge_base()
            result = await kb.create_backup()
            status = result.get("status", "unknown")
            logger.info("BackupScheduler: backup completed with status=%s", status)
            return result
        except Exception as exc:
            logger.error("BackupScheduler: backup failed: %s", exc)
            return {"status": "error", "message": "The backup failed. The backend log has the cause."}


def _next_run(now: datetime, target_hour: int) -> datetime:
    """The next *target_hour*:00 UTC after *now*: today, else tomorrow, also across a month or a year (#24077)."""
    today = now.replace(hour=target_hour, minute=0, second=0, microsecond=0)
    return today if today > now else today + timedelta(days=1)
