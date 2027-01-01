# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC ApprovalService — board approval gates (GH#8214).

Provides:
- ``ApprovalService.request_approval`` — create a pending approval record
- ``ApprovalService.decide`` — approve or reject, applying the post-decision hook (``approval_hooks``)
- ``ApprovalService.get_pending`` / ``get_decided`` — list the pending or the decided approvals of a company
- ``ApprovalService.log_decision_to_kb`` — post-decision hook: indexes to decisions KB (GH#8243)
- ``requires_approval`` — decorator that gates async methods behind a board approval

Rows are created and moved between statuses by ``services.approval_lifecycle``, the platform approval
service, with the company as its scope (#17043); only what is specific to Company OS lives here.
"""

import functools
import json
import logging
import uuid
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from autobot_shared.redis_client import get_async_redis_client
from models.approval import Approval
from services.approval_lifecycle import (
    ApprovalTransitionRefused,
    add_decision_comment,
    add_pending_approval,
    approval_scope_clause,
    decide_locked_approval,
    lock_approval_for_decision,
    pending_approval_clauses,
    require_same_content,
)

from ..company_scope import belongs_to_company
from ..exceptions import PublicMessageMixin
from ..models.enums import ActivityEventType, ApprovalStatus, ApprovalType
from .approval_hooks import (
    ApprovalHookError,
    record_approval_event,
    review_decider,
    run_post_commit_hook,
    run_post_decision_hook,
    validate_payload,
)
from .base import LLCServiceBase
from .wake_events import wake_for_decided_approval

logger = logging.getLogger(__name__)

_EVENT_REQUESTED = "llc:approval_requested"
_EVENT_DECIDED = "llc:approval_decided"


_DECISION_EVENT = {
    ApprovalStatus.APPROVED: ActivityEventType.APPROVAL_APPROVED,
    ApprovalStatus.REJECTED: ActivityEventType.APPROVAL_REJECTED,
}


class ApprovalRequiredError(Exception):
    """Raised when a gated operation is called without a valid approved approval."""

    def __init__(self, gate_type: ApprovalType) -> None:
        self.gate_type = gate_type
        super().__init__(f"Approval of type '{gate_type.value}' required before this operation")


class ApprovalNotFoundError(PublicMessageMixin, Exception):
    """Raised when an approval record cannot be located."""


class ApprovalStateError(PublicMessageMixin, Exception):
    """Raised when an approval is in an unexpected state for the requested action."""


class ApprovalCompanyMismatch(ApprovalStateError):
    """The approval belongs to another company. Its message names both company ids, so only a fixed text is public."""

    public_detail = "Approval does not belong to this company"


class ApprovalService(LLCServiceBase):
    """Manages LLC board approval gate records."""

    async def request_approval(
        self,
        session: AsyncSession,
        *,
        company_id: uuid.UUID,
        gate_type: ApprovalType,
        payload: Dict[str, Any],
        requested_by: uuid.UUID | str,
        actor_user_id: Optional[uuid.UUID] = None,
    ) -> Approval:
        """Create a pending approval record and emit a Redis event.

        Args:
            session: Async SQLAlchemy session (caller owns the transaction).
            company_id: Tenant company.
            gate_type: The gate type being requested.
            payload: Arbitrary context for the board reviewer.
            requested_by: Agent ID making the request, or a plain string for a
                platform-general requester. Widened to ``str`` in #16818 to match
                ``Approval.requested_by_agent``, which is a ``String(255)`` documented
                for exactly that case -- a system sweep has no agent UUID, and minting
                one to satisfy a type hint would put a fabricated identifier in an
                audit record.
            actor_user_id: The VERIFIED caller, recorded as the activity actor. ``requested_by``
                is whatever the caller claimed and is never used as the actor. ``None`` records
                the system as the actor.

        Returns:
            The newly created ``Approval`` row (status=PENDING), scoped to
            *company_id* -- the unified platform approval table (#17043).
        """
        # A gate whose approval executes its payload must carry one that can be executed (#8214); every
        # requester -- route, scheduler, chat tool -- is held to it here, not in one caller.
        validate_payload(gate_type, payload)
        approval = await add_pending_approval(
            session,
            title=f"{gate_type.value} approval",
            approval_type=gate_type.value,
            company_id=company_id,
            requested_by_agent=str(requested_by),
            context=payload,
        )
        await record_approval_event(
            session, approval, ActivityEventType.APPROVAL_REQUESTED, actor_user_id=actor_user_id
        )
        logger.info(
            "Approval requested: id=%s type=%s company=%s requested_by=%s",
            approval.id,
            gate_type.value,
            company_id,
            requested_by,
        )
        return approval

    async def publish_requested(self, approval: "Approval") -> None:
        """Publish approval_requested event — call AFTER the DB transaction commits."""
        await self._publish(
            _EVENT_REQUESTED,
            {
                "approval_id": str(approval.id),
                "company_id": str(approval.company_id),
                "type": approval.approval_type,
                "requested_by_agent_id": approval.requested_by_agent,
            },
        )

    async def decide(
        self,
        session: AsyncSession,
        *,
        approval_id: uuid.UUID,
        decision: ApprovalStatus,
        decided_by: uuid.UUID,
        content_version: Optional[str] = None,
        note: Optional[str] = None,
        author_type: Optional[str] = None,
    ) -> Approval:
        """Record an approve or reject decision.

        Args:
            session: Async SQLAlchemy session.
            approval_id: ID of the pending approval.
            decision: Must be ``APPROVED`` or ``REJECTED``.
            decided_by: Agent ID making the decision.
            content_version: What the decider read; checked on the locked row (#23882).
            note: What the decider wrote, stored as their comment; *author_type* is the verified caller's.

        Returns:
            Updated ``Approval`` row.

        Raises:
            ApprovalNotFoundError: approval_id does not exist.
            ApprovalStateError: approval is not in PENDING state, or decision
                value is not APPROVED/REJECTED.
            ApprovalHookError: the approved action cannot be applied, or the decider asked for it while another
                owner/admin exists (GH#8214); nothing is
                recorded, and the caller must roll back.
        """
        if decision not in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
            raise ApprovalStateError(f"Decision must be APPROVED or REJECTED, got {decision.value!r}")

        if note and not author_type:
            raise ValueError("a decision note needs the author type of the verified caller")

        approval = await lock_approval_for_decision(session, approval_id)
        if approval is None:
            raise ApprovalNotFoundError(f"Approval {approval_id} not found")
        require_same_content(approval, content_version)  # on the locked row, which the four eyes then judge
        try:
            # PENDING only: a company approval has no revision round, so no other status is decidable here.
            await decide_locked_approval(
                session, approval, decision, str(decided_by), allowed_from=(ApprovalStatus.PENDING.value,)
            )
        except ApprovalTransitionRefused:
            raise ApprovalStateError(f"Approval {approval_id} is already in state {approval.status!r}") from None
        add_decision_comment(session, approval.id, str(decided_by), author_type, note)
        # Same transaction as the status change: a hook that raises leaves the approval pending.
        self_approval = await review_decider(session, approval, decision, decided_by)  # four eyes (#8214)
        applied = await run_post_decision_hook(session, approval, decision, decided_by)
        await record_approval_event(
            session,
            approval,
            _DECISION_EVENT[decision],
            actor_user_id=decided_by,
            before={"status": ApprovalStatus.PENDING.value},
            after={"status": decision.value, "applied": applied, "self_approval": self_approval},
        )
        await wake_for_decided_approval(session, approval, decision.value)  # #19582: wake the requester
        logger.info(
            "Approval decided: id=%s decision=%s decided_by=%s",
            approval_id,
            decision.value,
            decided_by,
        )
        return approval

    async def finish_decision(self, approval: "Approval") -> None:
        """Run the half of the approved action that cannot be rolled back -- call AFTER the commit.

        A failure here is logged, not raised: the decision is committed and cannot be undone, and
        the database already holds the authority (the agent row, the new limit). A hire that failed to reach
        the heartbeat schedule is put back by the schedule reconciler (#20117, merged in #20151), which re-adds
        every enabled member missing from the schedule on its interval.
        """
        try:
            await run_post_commit_hook(approval)
        except Exception:
            logger.exception("Post-commit step failed for approval %s (type=%s)", approval.id, approval.approval_type)

    async def publish_decided(self, approval: "Approval", decision: ApprovalStatus) -> None:
        """Publish approval_decided event — call AFTER the DB transaction commits."""
        await self._publish(
            _EVENT_DECIDED,
            {
                "approval_id": str(approval.id),
                "company_id": str(approval.company_id),
                "type": approval.approval_type,
                "decision": decision.value,
                "decided_by_agent_id": approval.decided_by_user,
            },
        )

    async def log_decision_to_kb(self, approval: "Approval") -> None:
        """Post-decision hook: index the resolved approval into the decisions KB (GH#8243).

        Best-effort — never raises; KB failures are logged but do not affect callers.
        Call AFTER the DB transaction commits, alongside ``publish_decided``.
        """
        try:
            # Deferred (#21596): llc.kb pulls the vector stack, and this module is
            # imported at llc.scheduler package import (Celery registration).
            from ..kb.decision_log import (  # noqa: PLC0415 -- keeps llc.kb out of scheduler import
                DecisionLogWriter,
            )

            writer = DecisionLogWriter()
            await writer.write(approval)
        except Exception as exc:
            logger.warning(
                "Decision KB write failed for approval %s (non-fatal): %s",
                approval.id,
                exc,
            )

    async def get_pending(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        gate_type: Optional[ApprovalType] = None,
    ) -> List[Approval]:
        """Return all pending approvals for a company, optionally filtered by type.

        Args:
            session: Async SQLAlchemy session.
            company_id: Tenant company.
            gate_type: If provided, filter to this gate type only.

        Returns:
            List of ``Approval`` rows with status=PENDING, ordered oldest-first.
        """
        stmt = select(Approval).where(*pending_approval_clauses(company_id)).order_by(Approval.created_at)
        stmt = stmt.options(selectinload(Approval.comments))
        if gate_type is not None:
            stmt = stmt.where(Approval.approval_type == gate_type.value)

        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def get_decided(
        self, session: AsyncSession, company_id: uuid.UUID, gate_type: Optional[ApprovalType] = None, *, limit: int
    ) -> List[Approval]:
        """The *limit* latest approved or rejected approvals of a company, newest first, with their comments."""
        stmt = (
            select(Approval)
            .where(approval_scope_clause(company_id), Approval.status.in_([status.value for status in _DECISION_EVENT]))
            .order_by(Approval.decided_at.desc(), Approval.id)
            .limit(limit)
            .options(selectinload(Approval.comments))
        )
        if gate_type is not None:
            stmt = stmt.where(Approval.approval_type == gate_type.value)
        return list((await session.execute(stmt)).scalars().all())

    async def count_pending(self, session: AsyncSession, company_id: uuid.UUID) -> int:
        """Number of PENDING approvals in *company_id* (sidebar badge)."""
        result = await session.execute(
            select(func.count()).select_from(Approval).where(*pending_approval_clauses(company_id))
        )
        return int(result.scalar_one())

    @staticmethod
    async def _publish(channel: str, payload: Dict[str, Any]) -> None:
        """Best-effort Redis pub/sub publish — never raises."""
        redis = await get_async_redis_client()
        if redis is None:
            logger.warning("Redis unavailable; skipping publish to %s", channel)
            return
        try:
            await redis.publish(channel, json.dumps(payload))
        except Exception as exc:
            logger.warning("Failed to publish to %s: %s", channel, exc)


def requires_approval(gate_type: ApprovalType) -> Callable:
    """Decorator that gates an async method behind a validated board approval.

    The decorated function must accept an ``approval_id: uuid.UUID`` keyword
    argument.  When called, the decorator checks that a corresponding
    ``Approval`` with the right type and ``APPROVED`` status exists.

    Usage::

        class HireService(LLCServiceBase):
            @requires_approval(ApprovalType.HIRE)
            async def hire_agent(
                self,
                session: AsyncSession,
                *,
                approval_id: uuid.UUID,
                agent_name: str,
            ) -> ...:
                ...

    Raises:
        ApprovalRequiredError: No ``approval_id`` supplied.
        ApprovalNotFoundError: approval_id does not exist.
        ApprovalStateError: The approval is not APPROVED or is of the wrong type.
    """

    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        async def wrapper(self: Any, session: AsyncSession, *args: Any, **kwargs: Any) -> Any:
            approval_id: Optional[uuid.UUID] = kwargs.get("approval_id")
            if approval_id is None:
                raise ApprovalRequiredError(gate_type)

            result = await session.execute(select(Approval).where(Approval.id == approval_id))
            approval = result.scalar_one_or_none()

            if approval is None:
                raise ApprovalNotFoundError(f"Approval {approval_id} not found")
            if approval.approval_type != gate_type.value:
                raise ApprovalStateError(
                    f"Approval {approval_id} is type {approval.approval_type!r}, expected {gate_type.value!r}"
                )
            if approval.status != ApprovalStatus.APPROVED.value:
                raise ApprovalStateError(f"Approval {approval_id} has status {approval.status!r}, must be APPROVED")
            target_company_id: Optional[uuid.UUID] = kwargs.get("company_id")
            if target_company_id is not None and not belongs_to_company(approval, target_company_id):
                raise ApprovalCompanyMismatch(
                    f"Approval {approval_id} belongs to company {approval.company_id!r}, " f"not {target_company_id!r}"
                )

            return await fn(self, session, *args, **kwargs)

        # Attach gate_type metadata for introspection.
        wrapper.__approval_gate__ = gate_type  # type: ignore[attr-defined]
        return wrapper

    return decorator


__all__ = [
    "ApprovalService",
    "ApprovalRequiredError",
    "ApprovalNotFoundError",
    "ApprovalStateError",
    "ApprovalHookError",
    "requires_approval",
    "_EVENT_REQUESTED",
    "_EVENT_DECIDED",
]
