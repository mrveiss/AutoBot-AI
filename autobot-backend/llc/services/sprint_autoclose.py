# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sprint auto-close service (GH#8224).

Provides ``SprintAutoCloseService`` which:
  1. ``check_and_queue`` — finds expired active sprints, creates SPRINT_CLOSE
     approval requests for each (idempotent: skips sprints with pending approval).
  2. ``execute_close`` — called after board approves; closes sprint, computes
     actual_points, calls KB stub, rolls over incomplete items.

Rollover behaviour (GH#8224 configurable):
  - auto_rollover=true (default): incomplete items stay in next sprint backlog
    (sprint_id=null, backlog_position=0).
  - auto_rollover=false (manual_triage): items go to backlog with needs_triage=true.
"""

import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import List, Optional

from redis.exceptions import RedisError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.coordination.work_claims import ClaimConflict, ClaimUnavailable, release_scope, try_acquire
from autobot_shared.env_utils import env_int_clamped

from ..kb.sprint_summarizer import SprintKbSummarizer
from ..models.activity import ActorType, LLCActivityLog
from ..models.enums import ActivityEventType, ApprovalStatus, ApprovalType, SprintStatus, WorkItemStatus
from ..models.sprint import LLCSprint
from ..models.work_item import LLCWorkItem
from ..services.approval import ApprovalService
from .actor import audit, resolve_actor
from .base import LLCServiceBase

logger = logging.getLogger(__name__)

_INCOMPLETE_STATUSES = frozenset(
    [
        WorkItemStatus.BACKLOG.value,
        WorkItemStatus.READY.value,
        WorkItemStatus.IN_PROGRESS.value,
        WorkItemStatus.BLOCKED.value,
    ]
)

# #20209: the per-sprint claim that keeps the hourly re-run and a still-running first summary from overlapping.
# It must exceed the longest a summary can run: the summarizer's one LLM call uses the ``LLMService.chat`` default
# timeout of 60 s (services/llm_service.py), plus the direct-merge fallback and DB commit, so 1800 s is ample.
# Raise it with any longer LLM timeout; it still expires on its own if the holder dies.
SUMMARY_CLAIM_TTL_SECONDS = env_int_clamped("AUTOBOT_LLC_SPRINT_SUMMARY_CLAIM_TTL_SECONDS", 1800, min_v=60, max_v=86400)
_SUMMARY_CLAIM_SCOPE = "kb:llc-sprint-summary/{sprint_id}"
_SUMMARY_CLAIM_AGENT = "llc-sprint-summary"
_SUMMARY_CLAIM_INTENT = "summarize closed sprint KB"
# Backend outage only: ScopeError/HolderError are programming errors and must propagate.
# A redis ResponseError (e.g. a Lua script error) is a RedisError, so it is also treated as a backend failure
# and the summary runs unclaimed. A corrupt holder payload in the conflict path (decode_claim raising
# ValueError or KeyError) deliberately propagates: it is corrupt data, not an outage.
_CLAIM_BACKEND_ERRORS = (ClaimUnavailable, RedisError, OSError)


class SummaryOutcome(str, Enum):
    """Result of one ``summarize_closed_sprint`` run (#20209): ``SKIPPED`` means another run holds the claim."""

    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


_SYSTEM_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


def _closed_at_expr():
    """When the sprint closed: its SPRINT_COMPLETED activity time, else ``updated_at`` (#20209)."""
    completed = (
        select(func.max(LLCActivityLog.occurred_at))
        .where(
            LLCActivityLog.company_id == LLCSprint.company_id,
            LLCActivityLog.entity_type == "sprint",
            LLCActivityLog.entity_id == LLCSprint.id,
            LLCActivityLog.action == ActivityEventType.SPRINT_COMPLETED.value,
        )
        .scalar_subquery()
    )
    return func.coalesce(completed, LLCSprint.updated_at)


class SprintAutoCloseService(LLCServiceBase):
    """Manages sprint lifecycle from expiry detection through board-approved close."""

    def __init__(
        self,
        approval_service: Optional[ApprovalService] = None,
        summarizer: Optional[SprintKbSummarizer] = None,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._approval = approval_service or ApprovalService(activity_log=self.activity_log)
        self._summarizer = summarizer or SprintKbSummarizer()

    # ------------------------------------------------------------------
    # Phase 1 — detect expired sprints and queue approval
    # ------------------------------------------------------------------

    async def check_and_queue(
        self,
        session: AsyncSession,
        *,
        today: Optional[date] = None,
    ) -> List[LLCSprint]:
        """Find expired active sprints and create SPRINT_CLOSE approval requests.

        Idempotent: sprints with a pending_close_approval_id already set are
        skipped to avoid duplicate approval records.

        Args:
            session: Async SQLAlchemy session.
            today: Override for today's date (for testing). Defaults to UTC today.

        Returns:
            List of LLCSprint rows for which a new approval was just created.
        """
        today = today or datetime.now(timezone.utc).date()

        stmt = (
            select(LLCSprint)
            .where(
                LLCSprint.status == SprintStatus.ACTIVE.value,
                LLCSprint.end_date < today,
                LLCSprint.pending_close_approval_id.is_(None),
            )
            .with_for_update(skip_locked=True)
        )
        result = await session.execute(stmt)
        sprints: List[LLCSprint] = list(result.scalars().all())

        queued: List[LLCSprint] = []
        for sprint in sprints:
            approval = await self._approval.request_approval(
                session,
                company_id=sprint.company_id,
                gate_type=ApprovalType.SPRINT_CLOSE,
                payload={
                    "sprint_id": str(sprint.id),
                    "sprint_name": sprint.name,
                    "end_date": str(sprint.end_date),
                    "project_id": str(sprint.project_id),
                },
                requested_by=_SYSTEM_AGENT_ID,
            )
            sprint.pending_close_approval_id = approval.id
            await session.flush()

            await audit(
                self.activity_log,
                session,
                company_id=str(sprint.company_id),
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                event_type=ActivityEventType.APPROVAL_REQUESTED,
                entity_type="sprint",
                entity_id=str(sprint.id),
                after={"sprint_id": str(sprint.id), "approval_id": str(approval.id)},
            )

            queued.append(sprint)
            logger.info(
                "Sprint close approval queued: sprint_id=%s approval_id=%s",
                sprint.id,
                approval.id,
            )

        return queued

    async def publish_queued(self, sprints: List[LLCSprint]) -> None:
        """Publish SPRINT_CLOSE approval events after commit — call post-transaction."""
        for sprint in sprints:
            if sprint.pending_close_approval_id is not None:
                await self._approval._publish(
                    "llc:approvals:{company_id}".format(company_id=sprint.company_id),
                    {
                        "event": "sprint_close_requested",
                        "sprint_id": str(sprint.id),
                        "approval_id": str(sprint.pending_close_approval_id),
                        "company_id": str(sprint.company_id),
                    },
                )

    # ------------------------------------------------------------------
    # Phase 2 — execute close after board approval
    # ------------------------------------------------------------------

    async def execute_close(
        self,
        session: AsyncSession,
        *,
        sprint_id: uuid.UUID,
        approval_id: uuid.UUID,
        decided_by: uuid.UUID,
        actor_user_id: Optional[str] = None,
    ) -> LLCSprint:
        """Close a sprint after its SPRINT_CLOSE approval is granted.

        Steps:
          1. Validate approval is APPROVED for this sprint.
          2. Compute actual_points from DONE work items.
          3. Set sprint status → CLOSED.
          4. Roll over incomplete items.
          5. Write activity log entry.
        The KB summary is a separate step, ``summarize_closed_sprint``, run after the commit.

        Args:
            session: Async SQLAlchemy session.
            sprint_id: Sprint to close.
            approval_id: ID of the APPROVED Approval row (#17043).
            decided_by: Agent that granted approval.
            actor_user_id: The authenticated user who closed it (recorded as the actor);
                with none, the close is recorded as the system's act.

        Returns:
            Updated LLCSprint row.

        Raises:
            ValueError: Sprint not found, wrong status, or approval mismatch.
        """
        # -- Fetch and validate sprint --
        result = await session.execute(select(LLCSprint).where(LLCSprint.id == sprint_id).with_for_update())
        sprint = result.scalar_one_or_none()
        if sprint is None:
            raise ValueError(f"Sprint {sprint_id} not found")
        if sprint.status not in (SprintStatus.ACTIVE.value, SprintStatus.REVIEW.value):
            raise ValueError(f"Sprint {sprint_id} has status {sprint.status!r}; expected active or review")
        if sprint.pending_close_approval_id != approval_id:
            raise ValueError(
                f"Sprint {sprint_id} pending approval is " f"{sprint.pending_close_approval_id!r}, got {approval_id!r}"
            )

        # -- Validate the approval itself is APPROVED (GH#8473) --
        from models.approval import Approval as _Approval  # noqa: PLC0415 -- #17043

        approval_row = await session.execute(select(_Approval).where(_Approval.id == approval_id))
        approval_obj = approval_row.scalar_one_or_none()
        if approval_obj is None:
            raise ValueError(f"Approval {approval_id} not found")
        if approval_obj.status != ApprovalStatus.APPROVED.value:
            raise ValueError(f"Approval {approval_id} has status {approval_obj.status!r}; expected approved")

        # -- Compute actual_points from DONE items --
        points_result = await session.execute(
            select(func.coalesce(func.sum(LLCWorkItem.story_points), 0)).where(
                LLCWorkItem.sprint_id == sprint_id,
                LLCWorkItem.status == WorkItemStatus.DONE.value,
            )
        )
        actual_points: int = int(points_result.scalar_one())

        # -- Close the sprint --
        before_state = {"status": sprint.status, "actual_points": sprint.actual_points}
        sprint.status = SprintStatus.SPRINT_CLOSED.value
        sprint.actual_points = actual_points
        sprint.pending_close_approval_id = None
        await session.flush()

        # KB summarization (GH#8238) is NOT here: it archives a KB collection and calls an LLM, neither of which
        # a rollback undoes, and it would hold this row lock meanwhile. Callers run ``summarize_closed_sprint``
        # after the commit.

        # -- Roll over incomplete items --
        auto_rollover = await self._resolve_auto_rollover(session, sprint)
        rolled_count = await self._rollover_items(session, sprint_id=sprint_id, auto_rollover=auto_rollover)

        # -- Activity log --
        who = resolve_actor(user_id=actor_user_id)
        await audit(
            self.activity_log,
            session,
            company_id=str(sprint.company_id),
            actor_type=who.type,
            actor_id=who.id,
            metadata=who.metadata(),
            event_type=ActivityEventType.SPRINT_COMPLETED,
            entity_type="sprint",
            entity_id=str(sprint.id),
            before=before_state,
            after={
                "status": SprintStatus.SPRINT_CLOSED.value,
                "actual_points": actual_points,
                "rolled_over_items": rolled_count,
                "decided_by": str(decided_by),
            },
        )

        logger.info(
            "Sprint closed: sprint_id=%s actual_points=%d rolled_over=%d",
            sprint_id,
            actual_points,
            rolled_count,
        )
        return sprint

    def schedule_closed_sprint_summary(self, sprint_id: uuid.UUID) -> None:
        """Run :meth:`summarize_closed_sprint` in the background so a slow LLM call cannot hold the request open.

        The close is already committed; the summary takes only the id and opens its own session.
        """
        from autobot_shared.async_compat import fire_and_forget  # noqa: PLC0415

        fire_and_forget(self.summarize_closed_sprint(sprint_id), name=f"sprint-summary-{sprint_id}")

    async def summarize_closed_sprint(self, sprint_id: uuid.UUID) -> SummaryOutcome:
        """Archive and summarise a closed sprint's KB, in its own transaction, after the close committed.

        The close is the authority; the KB is derived from it. A failure here is logged and leaves the sprint
        closed with its KB collection intact (#20209), so ``rerun_unsummarized_closed_sprints`` picks it up,
        rather than undoing a decision that is already committed. Only one run per sprint holds the claim at a
        time; a run that cannot claim returns ``SKIPPED``.
        With the claim backend unavailable the summary runs unclaimed;
        a malformed scope or holder is a programming error and raises.
        """
        scope = _SUMMARY_CLAIM_SCOPE.format(sprint_id=sprint_id)
        task_id = f"summary-{uuid.uuid4()}"
        claimed, held = await self._try_claim(scope, task_id, sprint_id)
        if not claimed:
            logger.info("Sprint %s summary already running; skipping this run", sprint_id)
            return SummaryOutcome.SKIPPED
        try:
            done = await self._summarize_in_own_transaction(sprint_id)
        finally:
            if held:
                await self._release_claim(scope, task_id, sprint_id)
        return SummaryOutcome.DONE if done else SummaryOutcome.FAILED

    @staticmethod
    async def _try_claim(scope: str, task_id: str, sprint_id: uuid.UUID) -> tuple[bool, bool]:
        """Take the per-sprint claim through the claim registry; returns ``(may_run, holds_claim)``.

        With the claim backend unavailable or erroring, run unclaimed (True, False) rather than not at all.
        """
        try:
            outcome = await try_acquire(
                scope,
                agent_id=_SUMMARY_CLAIM_AGENT,
                task_id=task_id,
                intent=_SUMMARY_CLAIM_INTENT,
                ttl_s=SUMMARY_CLAIM_TTL_SECONDS,
            )
        except _CLAIM_BACKEND_ERRORS:
            logger.warning("Sprint %s summary claim failed; running without a claim", sprint_id, exc_info=True)
            return True, False
        held = not isinstance(outcome, ClaimConflict)
        return held, held

    @staticmethod
    async def _release_claim(scope: str, task_id: str, sprint_id: uuid.UUID) -> None:
        """Release the claim; an error is swallowed (it expires by TTL) so it never replaces the summary result."""
        try:
            await release_scope(scope, agent_id=_SUMMARY_CLAIM_AGENT, task_id=task_id)
        except _CLAIM_BACKEND_ERRORS:
            logger.warning("Sprint %s summary claim release failed; it expires by TTL", sprint_id, exc_info=True)

    async def _summarize_in_own_transaction(self, sprint_id: uuid.UUID) -> bool:
        """Run the summary in a fresh session; log and return False on failure."""
        from user_management.database import get_async_session_factory  # noqa: PLC0415

        try:
            async with get_async_session_factory()() as session:
                await self._summarizer.summarize_and_merge(sprint_id, session=session)
                await session.commit()
        except Exception:
            logger.exception("KB summary failed for closed sprint %s; the sprint stays closed", sprint_id)
            return False
        return True

    async def rerun_unsummarized_closed_sprints(self, *, lookback_days: int, batch_size: int) -> dict:
        """Re-run the summary for recently closed sprints that have none and whose KB collection is intact (#20209).

        Safe to repeat: the merge upserts by document id, and a sprint whose summary lands leaves the scan.
        ``failed`` counts runs that errored; ``skipped`` counts sprints another run already holds the claim for.
        """
        candidates = await self._unsummarized_closed_sprints(lookback_days, batch_size)
        counts = {"rerun": 0, "failed": 0, "skipped": 0}
        for sprint_id in candidates:
            if not await self._summarizer.has_unarchived_collection(sprint_id):
                continue
            counts["rerun"] += 1
            outcome = await self.summarize_closed_sprint(sprint_id)
            if outcome is not SummaryOutcome.DONE:
                counts[outcome.value] += 1
        logger.info(
            "Closed-sprint summary re-run: %d re-run, %d still failing, %d skipped (claimed by another run)",
            counts["rerun"],
            counts["failed"],
            counts["skipped"],
        )
        return counts

    async def _unsummarized_closed_sprints(self, lookback_days: int, batch_size: int) -> List[uuid.UUID]:
        """Closed sprints with no summary inside the window; warn for those past it that still hold a collection."""
        from user_management.database import get_async_session_factory  # noqa: PLC0415

        since = datetime.now(timezone.utc) - timedelta(days=lookback_days)
        closed_at = _closed_at_expr()
        base = select(LLCSprint.id).where(
            LLCSprint.status == SprintStatus.SPRINT_CLOSED.value, LLCSprint.kb_summary.is_(None)
        )
        async with get_async_session_factory()() as session:
            inside = await session.execute(base.where(closed_at >= since).order_by(closed_at).limit(batch_size))
            outside = await session.execute(base.where(closed_at < since).order_by(closed_at.desc()).limit(batch_size))
            candidates = list(inside.scalars().all())
            past_window = list(outside.scalars().all())
        for sprint_id in past_window:
            if await self._summarizer.has_unarchived_collection(sprint_id):
                logger.warning("Closed sprint %s is past the summary re-run window with no summary", sprint_id)
        return candidates

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _resolve_auto_rollover(self, session: AsyncSession, sprint: LLCSprint) -> bool:
        """Determine rollover mode: project override > company default (true)."""
        from ..models.sprint import LLCProject

        result = await session.execute(select(LLCProject.auto_rollover).where(LLCProject.id == sprint.project_id))
        project_override: Optional[bool] = result.scalar_one_or_none()
        if project_override is not None:
            return project_override
        return True  # company default: auto-rollover

    async def _rollover_items(
        self,
        session: AsyncSession,
        *,
        sprint_id: uuid.UUID,
        auto_rollover: bool,
    ) -> int:
        """Move incomplete items out of the sprint.

        auto_rollover=True: sprint_id → null, backlog_position=0.
        auto_rollover=False: sprint_id → null, needs_triage=True.

        Returns the count of rolled-over rows.
        """
        count_result = await session.execute(
            select(func.count(LLCWorkItem.id)).where(
                LLCWorkItem.sprint_id == sprint_id,
                LLCWorkItem.status.in_(list(_INCOMPLETE_STATUSES)),
            )
        )
        rolled_count = int(count_result.scalar_one())

        if rolled_count == 0:
            return 0

        if auto_rollover:
            await session.execute(
                update(LLCWorkItem)
                .where(
                    LLCWorkItem.sprint_id == sprint_id,
                    LLCWorkItem.status.in_(list(_INCOMPLETE_STATUSES)),
                )
                .values(sprint_id=None, backlog_position=0)
            )
        else:
            await session.execute(
                update(LLCWorkItem)
                .where(
                    LLCWorkItem.sprint_id == sprint_id,
                    LLCWorkItem.status.in_(list(_INCOMPLETE_STATUSES)),
                )
                .values(sprint_id=None, needs_triage=True)
            )

        return rolled_count


__all__ = ["SprintAutoCloseService"]
