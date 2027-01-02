# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Run status transitions for a heartbeat run (#16818, #620).

Sits beside `run_context` and `run_workspace`: one small module per per-run concern,
rather than another few dozen lines inside the scheduler.
"""

from datetime import datetime, timedelta, timezone
from itertools import takewhile
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from autobot_shared.backoff import exponential_backoff_delay
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc
from models.agent_org import AgentOrgNode
from models.heartbeat import STOPPED_STATUSES, AgentRuntimeState, AgentWakeupRequest

from ..models.enums import LLCRunStatus
from ..models.heartbeat_run import LLCHeartbeatRun
from ..services.run_checkouts import ReleaseWhy, drop_released_fences, release_checkouts_for_run
from ..services.run_liveness import run_age_anchor, stall_cutoff

logger = get_logger(__name__)

#: A run in one of these states is "this agent is already being worked" (#19582): an
#: event wake is not started beside it, the same rule replay and the comment wake had.
ACTIVE_RUN_STATUSES = (LLCRunStatus.QUEUED.value, LLCRunStatus.RUNNING.value)

#: Written to a run that lost the claim to another RUNNING run of the same agent.
SUPERSEDED_REASON = "superseded: the agent already has a RUNNING run (#19582)"

#: Written to a run whose agent was stopped after the run was made (#24484).
STOPPED_REASON = "the agent's heartbeat was stopped before the run started"

#: Why and by whom a superseded run's checkouts are released: the system, returning the items to the queue.
_SUPERSEDED_RELEASE = ReleaseWhy(reason=LLCRunStatus.SKIPPED.value, source="run_superseded")

#: Written to a run refused because its agent has no ``agent_org_nodes`` row to lock (#19642).
NO_ORG_NODE_REASON = "the agent has no org-node row; the run was not claimed"


#: The longest wait between two runs of an agent whose claims keep failing, and how many failures are counted:
#: 2 s doubled that often is past the cap.
CLAIM_BACKOFF_CAP_SECONDS = 600.0
_CLAIM_FAILURES_COUNTED = 10


class RunSuperseded(Exception):
    """The run was not started: another run of the same agent is RUNNING (#19582), or the agent was stopped (#24484)."""


async def latest_run_in(
    session: AsyncSession, agent_id: str, statuses: tuple, *extra: Any
) -> Optional[LLCHeartbeatRun]:
    """The newest run of *agent_id* whose status is in *statuses* (and *extra*), or ``None``.

    One finder for the scheduler's rate-limited resume and the event wake's
    active-run check (:func:`active_run`), instead of one query per caller.
    """
    result = await session.execute(
        select(LLCHeartbeatRun)
        .where(LLCHeartbeatRun.agent_id == agent_id, LLCHeartbeatRun.status.in_(statuses), *extra)
        .order_by(LLCHeartbeatRun.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


def is_live(entity: Any = LLCHeartbeatRun) -> Any:
    """SQL: the run is younger than the stalled-run sweep's deadline (#19582 review).

    A QUEUED or RUNNING row left behind by a crash or restart is not the agent being
    busy -- counting it would SKIP every later run and every wake for ever. The age
    and the deadline are the sweep's own (#16817), which owns closing such rows out;
    this check only stops them blocking, it never reaps.
    """
    return run_age_anchor(entity) > stall_cutoff()


async def active_run(session: AsyncSession, agent_id: str) -> Optional[LLCHeartbeatRun]:
    """The newest live QUEUED or RUNNING run of *agent_id*: the agent is busy."""
    return await latest_run_in(session, agent_id, ACTIVE_RUN_STATUSES, is_live())


async def _open_rate_limit(session: AsyncSession, agent_id: str) -> Optional[LLCHeartbeatRun]:
    """The run whose provider asked for a wait that is not over (``retry_after``), whatever run was made after it."""
    limited, not_over = (LLCRunStatus.RATE_LIMITED.value,), LLCHeartbeatRun.retry_after > now_utc()
    return await latest_run_in(session, agent_id, limited, not_over)


async def rate_limit_is_open(session: AsyncSession, agent_id: str) -> bool:
    """Whether the agent's provider asked it to wait and that time is not over."""
    return await _open_rate_limit(session, agent_id) is not None


async def rate_limited_run_of(session: AsyncSession, agent_id: str) -> Optional[LLCHeartbeatRun]:
    """The rate-limited run the schedule waits for or resumes: one whose wait is not over, else the newest."""
    waiting = await _open_rate_limit(session, agent_id)
    return waiting or await latest_run_in(session, agent_id, (LLCRunStatus.RATE_LIMITED.value,))


async def claims_back_off(session: AsyncSession, agent_id: str) -> bool:
    """Whether the agent has to wait because its newest runs failed unclaimed.

    A run that failed before its claim has no ``started_at``: the claim that writes it was rolled back. That wait
    doubles with each one in a row, and any other run ends the row. Read from the stored runs, so every worker sees the
    same wait.
    """
    result = await session.execute(
        select(LLCHeartbeatRun.id, LLCHeartbeatRun.status, LLCHeartbeatRun.started_at)
        .where(LLCHeartbeatRun.agent_id == agent_id)
        .order_by(LLCHeartbeatRun.created_at.desc())
        .limit(_CLAIM_FAILURES_COUNTED)
    )
    newest = result.all()
    unclaimed = list(takewhile(lambda r: r.status == LLCRunStatus.FAILED.value and r.started_at is None, newest))
    if not unclaimed:
        return False
    wait = exponential_backoff_delay(len(unclaimed), cap=CLAIM_BACKOFF_CAP_SECONDS)
    return await _is_run(session, unclaimed[0].id, LLCHeartbeatRun.finished_at > now_utc() - timedelta(seconds=wait))


async def _is_run(session: AsyncSession, run_id: UUID, condition: Any) -> bool:
    """Whether *condition* holds for the stored run."""
    found = await session.execute(select(LLCHeartbeatRun.id).where(LLCHeartbeatRun.id == run_id, condition))
    return found.first() is not None


def _agent_is_stopped() -> Any:
    """SQL: the heartbeat of the run's agent is paused, in error or terminated (#24484)."""
    return exists().where(
        AgentRuntimeState.agent_id == LLCHeartbeatRun.agent_id, AgentRuntimeState.status.in_(STOPPED_STATUSES)
    )


def _claim_running(run_id: UUID) -> Any:
    """UPDATE that marks *run_id* RUNNING only while it is QUEUED and no OTHER live run of its agent is RUNNING.

    QUEUED, because a run that was cancelled or recovered before its task got here must not start. Nor does one whose
    agent was stopped since the run was made: a stop committed before this claim counts (#24484).

    This is the per-agent claim (#19582): a tick and an event can each create a run,
    but only one of them can hold RUNNING, so the two never run the agent at once.
    It is race-free only under :func:`_lock_agent`, which :func:`claim_running` takes.
    """
    other = aliased(LLCHeartbeatRun)
    busy = exists().where(
        other.agent_id == LLCHeartbeatRun.agent_id,
        other.status == LLCRunStatus.RUNNING.value,
        other.id != run_id,
        is_live(other),
    )
    return (
        update(LLCHeartbeatRun)
        .where(LLCHeartbeatRun.id == run_id, LLCHeartbeatRun.status == LLCRunStatus.QUEUED.value, ~busy)
        .where(~_agent_is_stopped())
        .values(status=LLCRunStatus.RUNNING.value, started_at=datetime.now(tz=timezone.utc))
        .execution_options(synchronize_session=False)
    )


async def _lock_agent(session: AsyncSession, agent_id: str) -> bool:
    """Row-lock the agent's ``agent_org_nodes`` row until this transaction ends.

    Serializes claims per agent (#19582 review). Without it, two claims for
    different runs of one agent each evaluate ``NOT EXISTS`` against a snapshot that
    predates the other's uncommitted RUNNING, and under READ COMMITTED both win. With
    it, the second claim waits for the first to commit, and its UPDATE -- a new
    statement, so a new snapshot -- sees that RUNNING row. SQLite renders no
    ``FOR UPDATE``; it serializes writers on the database lock instead.

    Returns whether a row was locked: ``False`` means the agent has none (#19642).
    """
    locked = await session.execute(
        select(AgentOrgNode.id).where(AgentOrgNode.agent_id == agent_id).order_by(AgentOrgNode.id).with_for_update()
    )
    return locked.first() is not None


async def _refusal_reason(session: AsyncSession, run_id: UUID, agent_id: str) -> Optional[str]:
    """Why the claim was refused (``None`` if it was taken); the caller commits."""
    if not await _lock_agent(session, agent_id):
        if agent_id:
            logger.warning("Run %s of agent %r not claimed: the agent has no org-node row to lock", run_id, agent_id)
        else:
            logger.warning("Run %s not claimed: run row missing, so there is no agent to lock", run_id)
        return NO_ORG_NODE_REASON
    claimed = await session.execute(_claim_running(run_id))
    if claimed.rowcount != 0:
        return None
    return STOPPED_REASON if await _is_run(session, run_id, _agent_is_stopped()) else SUPERSEDED_REASON


async def claim_running(session: AsyncSession, run_id: UUID, agent_id: str) -> bool:
    """Take the per-agent RUNNING claim for *run_id* in *session*; the caller commits.

    ``False`` when the agent has no ``agent_org_nodes`` row (#19642): there is nothing
    to serialize on, so the claim is refused rather than taken unserialized -- a run of
    an agent that is not in the org does not start.
    """
    return await _refusal_reason(session, run_id, agent_id) is None


async def _mark_superseded(session: AsyncSession, run_id: UUID, reason: str) -> None:
    """Close out a run that did not get the claim as SKIPPED, with *reason* on the row.

    A claim may already have stamped this run on work items (``live_run_id`` falls back to a QUEUED run), and a
    SKIPPED run is never swept, so its checkouts are released here through the one shared release, in the same
    transaction as the status write; the fences are dropped after the commit (#21476).
    """
    run = await session.get(LLCHeartbeatRun, run_id)
    if run is None:
        logger.warning("Run %s: superseded run row missing; nothing to release", run_id)
        return
    if run.status != LLCRunStatus.QUEUED.value:
        logger.info("Run %s not started: it is already %s", run_id, run.status)
        return
    run.status = LLCRunStatus.SKIPPED.value
    run.finished_at = datetime.now(tz=timezone.utc)
    run.error = reason
    released = await release_checkouts_for_run(session, run, _SUPERSEDED_RELEASE)
    await session.commit()
    await drop_released_fences(released)
    logger.info("Run %s not started: %s (released %d checkout(s))", run_id, reason, len(released))


async def mark_running(factory: Any, run_id: UUID) -> Optional[int]:
    """Read `retry_count`, then mark the run RUNNING. ``None`` if that failed.

        The read comes first so backoff is computed from the count before this attempt.
        On failure the run is marked FAILED here -- the status write belongs with the
        attempt that failed -- but the workspace release does NOT: the caller owns that,
        so that every exit from `_run_adapter` has its release where a reader of
        `_run_adapter` can see it. Extracted from that function to keep it inside the
        65-line limit (#620), and placed beside `run_context` and `run_workspace`, which hold the
    other per-run concerns.

    Raises :class:`RunSuperseded` (after marking the run SKIPPED) when another run of
    the same agent is already RUNNING -- see :func:`_claim_running` (#19582).
    """
    try:
        async with factory() as session:
            retry_count = await _claim_or_supersede(session, run_id)
            await session.commit()
        return retry_count
    except RunSuperseded:
        raise
    except Exception as exc:
        logger.exception("Failed to mark run %s as RUNNING — marking FAILED", run_id)
        await _mark_failed(factory, run_id, exc)
        return None


def consume_wakeup(run_id: UUID, agent_id: str) -> Any:
    """UPDATE that marks the wakeup request *run_id* was started for, if any, as consumed (#24484).

    In the transaction of the claim: the request of a run that never holds RUNNING stays pending. A cancel does the
    same for a run that was not claimed yet, so that the request does not start another one.
    """
    return (
        update(AgentWakeupRequest)
        .where(
            AgentWakeupRequest.agent_id == agent_id,
            AgentWakeupRequest.consumed_by_run_id == run_id,
            AgentWakeupRequest.consumed_at.is_(None),
        )
        .values(consumed_at=now_utc())
        .execution_options(synchronize_session=False)
    )


async def _claim_or_supersede(session: AsyncSession, run_id: UUID) -> int:
    """The run's `retry_count` once it holds RUNNING; :class:`RunSuperseded` if it lost."""
    result = await session.execute(
        select(LLCHeartbeatRun.retry_count, LLCHeartbeatRun.agent_id).where(LLCHeartbeatRun.id == run_id)
    )
    row = result.first()
    agent_id = row.agent_id if row else ""
    reason = await _refusal_reason(session, run_id, agent_id)
    if reason is not None:
        await _mark_superseded(session, run_id, reason)
        raise RunSuperseded(reason)
    await session.execute(consume_wakeup(run_id, agent_id))
    return (row.retry_count if row else 0) or 0


async def _mark_failed(factory: Any, run_id: UUID, exc: Exception) -> None:
    """Write FAILED for a run whose RUNNING claim raised; a second failure is only logged.

    Only while it is QUEUED or RUNNING: one that was cancelled or recovered in the meantime keeps that (#24484).
    """
    try:
        async with factory() as session:
            await session.execute(
                update(LLCHeartbeatRun)
                .where(LLCHeartbeatRun.id == run_id, LLCHeartbeatRun.status.in_(ACTIVE_RUN_STATUSES))
                .values(status=LLCRunStatus.FAILED.value, finished_at=datetime.now(tz=timezone.utc), error=str(exc))
            )
            await session.commit()
    except Exception:
        logger.exception("Could not write FAILED status for run %s", run_id)
