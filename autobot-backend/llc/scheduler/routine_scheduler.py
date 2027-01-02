# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC RoutineScheduler — fires routines via Redis sorted set (GH#8229).

Architecture:
  - sorted set key: ``llc:heartbeat:schedule``
  - member format:  ``routine:<uuid>``
  - score:          Unix timestamp (float) of next fire time

Startup loads all ACTIVE routines and inserts them (nx=True — never overwrites
an existing scheduled time so concurrent workers don't race).  The polling loop
uses ZRANGEBYSCORE ... LIMIT 1 to claim one item per tick, dispatches it via
RoutineService.record_run(), then re-inserts the member with the next fire time.

Fire times come from ``autobot_shared.schedule_spec.next_runs``, the function the preview route uses
(#18432).  A one-off routine is paused by the run that fires it.

Croniter is required (``pip install croniter``).  If the library is missing the
scheduler logs a warning and skips routine scheduling gracefully.

Session handling: each dispatch opens a fresh AsyncSession via
get_async_session_factory() to avoid idle_in_transaction_session_timeout.
"""

import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.schedule_spec import next_runs

from .dispatch_gate import agent_ref_block_reason, record_budget_refusal
from .schedule_members import reschedule_after_start, routine_due_members

logger = get_logger(__name__)

_SCHEDULE_KEY = "llc:heartbeat:schedule"
_POLL_INTERVAL = 5.0  # seconds between sorted-set polls
_RETRY_DELAY = 60  # seconds before a routine that failed to dispatch is tried again
_BEFORE_ANY_RUN = datetime(2000, 1, 1, tzinfo=timezone.utc)  # asks a one-off for its instant, past or not


def routine_spec(routine: Any) -> dict:
    """The routine's stored spec; one without (every older routine) is its cron string in UTC."""
    stored = getattr(routine, "schedule_spec", None)
    if isinstance(stored, dict):
        return stored
    return {"kind": "cron", "timezone": "UTC", "cron": routine.cron_schedule}


def next_fire_ts(spec: Mapping[str, Any], now: datetime, last_fired_at: Optional[datetime]) -> Optional[float]:
    """When the scheduler fires *spec* next, or None when it never will again.

    A one-off that is due and has not fired keeps its own instant, so a restart does not lose it.
    """
    once = spec["kind"] == "once"
    runs = next_runs(spec, _BEFORE_ANY_RUN if once else now, 1)
    if not runs:
        return None
    due = runs[0].timestamp()
    if once and last_fired_at is not None and last_fired_at.timestamp() >= due:
        return None
    return due


def _croniter_missing() -> bool:
    try:
        import croniter  # noqa: F401
    except ImportError:
        return True
    return False


class RoutineScheduler:
    """Polls the sorted set and dispatches due routines."""

    def __init__(self, poll_interval: float = _POLL_INTERVAL) -> None:
        self._poll_interval = poll_interval
        self._running = False
        self._task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------
    # Startup / shutdown
    # ------------------------------------------------------------------

    async def startup(self) -> None:
        """Load routines into the schedule and start the polling loop."""
        await self._load_routines()
        self._running = True
        self._task = asyncio.ensure_future(self._poll_loop())

    async def shutdown(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _load_routines(self) -> None:
        """Load ACTIVE routines into ``llc:heartbeat:schedule`` (nx=True)."""
        if _croniter_missing():
            logger.warning("croniter not installed — routine scheduling disabled")
            return

        try:
            from user_management.database import get_async_session_factory

            from ..models.enums import RoutineStatus
            from ..services.routine_service import RoutineService

            svc = RoutineService()
            factory = get_async_session_factory()
            async with factory() as session:
                # One scheduler runs the routines of every company.
                routines = await svc.list(session, company_id=None, status=RoutineStatus.ACTIVE, limit=10000)
        except Exception as exc:
            logger.warning("Failed to load routines for scheduling: %s", exc)
            return

        redis = await get_async_redis_client()
        if redis is None:
            logger.warning("Redis unavailable — skipping routine schedule load")
            return

        now = datetime.now(tz=timezone.utc)
        scheduled = 0
        for routine in routines:
            try:
                next_ts = next_fire_ts(routine_spec(routine), now, routine.last_fired_at)
                if next_ts is None:
                    continue
                await redis.zadd(
                    _SCHEDULE_KEY,
                    {f"routine:{routine.id}": next_ts},
                    nx=True,
                )
                scheduled += 1
            except Exception as exc:
                logger.warning("Failed to schedule routine %s: %s", routine.id, exc)
        logger.info("RoutineScheduler: scheduled %d of %d active routines", scheduled, len(routines))

    async def _poll_loop(self) -> None:
        """Continuously poll for due items and dispatch them."""
        while self._running:
            try:
                await self._process_due()
            except Exception as exc:
                logger.error("RoutineScheduler poll error: %s", exc)
            await asyncio.sleep(self._poll_interval)

    async def _process_due(self) -> None:
        """Pop and dispatch all members whose score ≤ now."""
        redis = await get_async_redis_client()
        if redis is None:
            return

        now_ts = time.time()
        due_items = routine_due_members(await redis.zrangebyscore(_SCHEDULE_KEY, "-inf", now_ts, withscores=False))

        for member in due_items:
            member_str = decode_redis_value(member)
            # Remove from schedule before dispatch to avoid double-fire
            removed = await redis.zrem(_SCHEDULE_KEY, member_str)
            if not removed:
                continue  # another worker already claimed it

            if member_str.startswith("routine:"):
                routine_id_str = member_str[len("routine:") :]
                await self._dispatch_routine(routine_id_str)

    async def _dispatch_routine(self, routine_id_str: str) -> None:
        """Record a run and re-queue the routine at its next fire time."""
        if _croniter_missing():
            logger.error(
                "croniter not installed — routine %s cannot be rescheduled; retrying in %ds",
                routine_id_str,
                _RETRY_DELAY,
            )
            await self._readd_for_retry(routine_id_str)
            return

        try:
            fired = await self._fire(uuid.UUID(routine_id_str))
            if fired is not None:
                # After the commit. A failure is logged, not raised: the retry path would fire the
                # routine a second time for a run that already exists (#20117, shared with agents).
                await reschedule_after_start("Routine", self._zadd_next_fire, uuid.UUID(routine_id_str), *fired)
        except Exception as exc:
            logger.error("Failed to dispatch routine %s: %s", routine_id_str, exc)
            await self._readd_for_retry(routine_id_str)

    async def _fire(self, routine_id: uuid.UUID) -> Optional[tuple[dict, datetime]]:
        """Commit one run. Returns the spec and fire time to re-queue from, or None when no run was made."""
        from user_management.database import get_async_session_factory

        from ..models.enums import RoutineStatus
        from ..services.routine_service import RoutineService

        svc = RoutineService()
        async with get_async_session_factory()() as session:
            routine = await svc.get(session, routine_id)
            if routine is not None and routine_spec(routine)["kind"] == "once":
                # Row lock: a second worker holding the same member waits, then reads PAUSED.
                await session.refresh(routine, with_for_update=True)
            if routine is None or routine.status != RoutineStatus.ACTIVE:
                logger.info("RoutineScheduler: routine %s is archived, paused or gone — not re-queued", routine_id)
                return None
            spec = routine_spec(routine)  # read before a refusal record may roll the session back

            # FR-GOV-05: skip if company or assignee agent is paused/terminated
            company_id = str(routine.company_id) if getattr(routine, "company_id", None) else ""
            agent_id = str(routine.assignee_agent_id) if routine.assignee_agent_id else None
            reason = await agent_ref_block_reason(session, agent_id, company_id)
            if reason is not None:
                logger.info("RoutineScheduler: skipping %s — %s (FR-GOV-05)", routine_id, reason)
                await record_budget_refusal(session, company_id, agent_id, reason)
                await self._requeue_blocked(routine_id, spec)
                return None

            fired_at = datetime.now(tz=timezone.utc)
            routine.last_fired_at = fired_at
            if spec["kind"] == "once" and next_fire_ts(spec, fired_at, fired_at) is None:
                routine.status = RoutineStatus.PAUSED  # in the run's transaction: it cannot run again
            await svc.record_run(session, routine_id, status="queued")
            await session.commit()
            logger.info("RoutineScheduler: dispatched routine %s (run queued)", routine_id)
            return spec, fired_at

    async def _requeue_blocked(self, routine_id: uuid.UUID, spec: dict) -> None:
        """Re-queue a routine refused by FR-GOV-05 so it resumes when unpaused; a due one-off waits a retry delay."""
        next_ts = next_fire_ts(spec, datetime.now(tz=timezone.utc), None)
        if next_ts is None:
            return
        if spec["kind"] == "once":
            next_ts = max(next_ts, time.time() + _RETRY_DELAY)
        redis = await get_async_redis_client()
        if redis is None:
            raise RuntimeError(f"Redis unavailable — cannot re-queue paused routine {routine_id}")
        await redis.zadd(_SCHEDULE_KEY, {f"routine:{routine_id}": next_ts})

    async def _zadd_next_fire(self, routine_id: Any, spec: dict, fired_at: datetime) -> None:
        redis = await get_async_redis_client()
        if redis is None:
            raise RuntimeError("Redis unavailable")
        next_ts = next_fire_ts(spec, datetime.now(tz=timezone.utc), fired_at)
        if next_ts is not None:
            await redis.zadd(_SCHEDULE_KEY, {f"routine:{routine_id}": next_ts})

    async def _readd_for_retry(self, routine_id_str: str) -> None:
        """Put a claimed routine back a short delay from now so it is not lost (nx: never move a fire time)."""
        try:
            redis = await get_async_redis_client()
            if redis is None:
                logger.error("Redis unavailable — routine %s not re-added after a failed dispatch", routine_id_str)
                return
            await redis.zadd(_SCHEDULE_KEY, {f"routine:{routine_id_str}": time.time() + _RETRY_DELAY}, nx=True)
        except Exception as exc:
            logger.error("Could not re-add routine %s after a failed dispatch: %s", routine_id_str, exc)

    async def on_run_complete(
        self,
        run_id: str,
        agent_id: str,
        status: str,
        work_item_id: Optional[str] = None,
        context_snapshot: Optional[dict] = None,
        *,
        company_id: Optional[str],
    ) -> None:
        """Post-heartbeat hook — write diary entry to KB when a run terminates.

        Called by the adapter layer (or test harness) after a heartbeat run
        reaches ``succeeded`` or ``failed``.  Delegates to
        ``AgentDiaryKbWriter`` which is best-effort and will not propagate
        exceptions.

        Args:
            run_id: Heartbeat run identifier.
            agent_id: Agent that completed the run.
            status: Terminal status string (``"succeeded"`` or ``"failed"``).
            work_item_id: Optional work item checked out during the run.
            context_snapshot: JSONB context snapshot from ``LLCHeartbeatRun``.
            company_id: The agent's own company, never the work item's: the write guard compares the two (#15989).
        """
        if status not in ("succeeded", "failed", "completed"):
            return

        try:
            from user_management.database import get_async_session_factory

            from ..kb.diary_writer import AgentDiaryKbWriter

            async with get_async_session_factory()() as session:
                await AgentDiaryKbWriter().write_from_run(
                    run_id=run_id,
                    agent_id=agent_id,
                    status=status,
                    work_item_id=work_item_id,
                    context_snapshot=context_snapshot,
                    company_id=company_id,
                    session=session,
                )
        except Exception:
            logger.warning(
                "RoutineScheduler.on_run_complete: diary write failed for run_id=%s",
                run_id,
                exc_info=True,
            )
