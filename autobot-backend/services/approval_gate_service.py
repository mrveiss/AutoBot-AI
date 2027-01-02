# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Approval Gate Service (#1402)

Manages the full approval lifecycle: create, approve, reject,
request revision, resubmit, and comment. Publishes WebSocket
notifications for pending approvals.
"""

import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from autobot_shared.logging_manager import get_logger
from autobot_shared.store_authority import system_of_record
from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalComment, ApprovalStatus, TaskApprovalLink
from services.approval_execution import (
    action_needs_elevated_approver,
    admin_only_actions,
    release_declined_action,
    resume_decided_approval,
    review_decision,
    run_post_approval_actions,
    set_verified_decider,
)
from services.approval_lifecycle import (
    APPROVAL_TRANSITIONS,
    add_pending_approval,
    approval_unexpired_clause,
    claim_approval_transition,
    is_approval_expired,
    reopen_approval_for_review,
)
from services.approval_record_fields import record_fields, stored_form
from services.approval_source_policy import (
    is_restricted_source,
    open_to_non_admins_clause,
    refuse_revision_without_reviser,
)

logger = get_logger(__name__)
SYSTEM_OF_RECORD = system_of_record("approval")


class ApprovalGateService:
    """Service for approval gate CRUD and lifecycle transitions."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # -- Create --------------------------------------------------------

    async def create_approval(
        self,
        title: str,
        approval_type: str,
        requested_by_agent: str | None = None,
        description: str | None = None,
        workflow_id: str | None = None,
        workflow_step: str | None = None,
        context: Dict[str, Any] | None = None,
        task_ids: List[str] | None = None,
        company_id: uuid.UUID | None = None,
        *,
        source: str | None = None,
        risk_tier: Any = None,
        expires_at: datetime | None = None,
        payload_hash: str | None = None,
        resume_ref: str | None = None,
        owner_user: str | None = None,
        approval_id: uuid.UUID | None = None,
    ) -> Approval:
        """Create a new approval gate request (company-scoped when *company_id* is given, #18430).

        *approval_id* lets a caller that must write its audit row FIRST name the row it will describe (#17038).

        The keyword-only record fields (#13421) are for server-side emitters; they are validated
        by ``record_fields`` and are deliberately not accepted from the HTTP create route.
        """
        if company_id is not None and expires_at is not None:
            # No sweep or decision path handles a scoped expiry, so the row would block its work for good.
            raise ValueError("a company-scoped approval cannot carry expires_at yet")
        description, context = stored_form(source, description, context)  # #13421: hash what is stored
        approval = await add_pending_approval(
            self.session,
            **({"id": approval_id} if approval_id else {}),
            company_id=company_id,
            title=title,
            description=description,
            approval_type=approval_type,
            requested_by_agent=requested_by_agent,
            workflow_id=workflow_id,
            workflow_step=workflow_step,
            context=context or {},
            **record_fields(
                source=source,
                risk_tier=risk_tier,
                expires_at=expires_at,
                payload_hash=payload_hash,
                resume_ref=resume_ref,
                context=context,
                owner_user=owner_user,
            ),
        )
        for tid in task_ids or ():
            self.session.add(TaskApprovalLink(approval_id=approval.id, task_id=tid))

        await self.session.commit()
        await self.session.refresh(approval)
        await self.session.refresh(approval, attribute_names=["comments", "task_links"])

        await self._notify("approval_pending", approval)
        logger.info("Approval %s created: type=%s, agent=%s", approval.id, approval_type, requested_by_agent)
        return approval

    # -- Status transitions --------------------------------------------

    async def approve(
        self,
        approval_id: uuid.UUID,
        decided_by: str,
        comment: str | None = None,
        *,
        author_type: str,
        decider_id: uuid.UUID | None = None,
    ) -> Approval:
        """Approve a pending approval gate, then run whatever it proposed (#17038/#17043).

        ``decider_id`` is the authenticated person's user id (#18430); handlers that care who decided compare it,
        never ``decided_by`` (a display name).

        A decider the action refuses raises here and the approval stays pending (#18978). The transition then
        commits first; ``run_post_approval_actions`` cannot fail the approval decision, only what happens after it.
        """
        await self._review_decider(approval_id, decider_id)
        approval = await self._transition(
            approval_id,
            ApprovalStatus.APPROVED,
            decided_by,
            comment,
            author_type,
        )
        set_verified_decider(approval, decider_id)
        await run_post_approval_actions(approval, self.session)
        return approval

    async def reject(
        self,
        approval_id: uuid.UUID,
        decided_by: str,
        comment: str | None = None,
        *,
        author_type: str,
    ) -> Approval:
        """Reject a pending approval gate."""
        return await self._transition(
            approval_id,
            ApprovalStatus.REJECTED,
            decided_by,
            comment,
            author_type,
        )

    async def request_revision(
        self,
        approval_id: uuid.UUID,
        decided_by: str,
        comment: str | None = None,
        *,
        author_type: str,
    ) -> Approval:
        """Request revision on a pending approval gate."""
        refuse_revision_without_reviser((await self._get_or_raise(approval_id)).source)
        return await self._transition(
            approval_id,
            ApprovalStatus.REVISION_REQUESTED,
            decided_by,
            comment,
            author_type,
        )

    async def resubmit(
        self,
        approval_id: uuid.UUID,
        description: str | None = None,
        context: Dict[str, Any] | None = None,
        *,
        actor: str,
        check: Callable[[Approval], None] | None = None,
    ) -> Approval:
        """Resubmit after revision request, reset to pending.

        The row is locked and re-read first: the write is by primary key, so without that it would
        overwrite a decision committed since this session loaded it. *check* (who may resubmit, and
        with what) runs on that fresh row and raises to refuse.
        """
        approval = await self._get_or_raise(approval_id)
        await self.session.refresh(approval, with_for_update=True)
        if check is not None:
            check(approval)
        reopen_approval_for_review(self.session, approval, description, context, actor=actor)

        await self.session.commit()
        await self.session.refresh(approval)
        await self.session.refresh(approval, attribute_names=["comments", "task_links"])
        await self._notify("approval_pending", approval)
        logger.info("Approval %s resubmitted", approval_id)
        return approval

    # -- Comments ------------------------------------------------------

    async def add_comment(
        self,
        approval_id: uuid.UUID,
        author: str,
        body: str,
        *,
        author_type: str,
    ) -> ApprovalComment:
        """Add a comment to an approval."""
        await self._get_or_raise(approval_id)
        comment = ApprovalComment(
            approval_id=approval_id,
            author=author,
            author_type=author_type,
            body=body,
        )
        self.session.add(comment)
        await self.session.commit()
        await self.session.refresh(comment)
        return comment

    # -- Task linking --------------------------------------------------

    async def link_task(
        self,
        approval_id: uuid.UUID,
        task_id: str,
        task_type: str = "github_issue",
    ) -> TaskApprovalLink:
        """Link a task/issue to an approval."""
        await self._get_or_raise(approval_id)
        link = TaskApprovalLink(
            approval_id=approval_id,
            task_id=task_id,
            task_type=task_type,
        )
        self.session.add(link)
        await self.session.commit()
        await self.session.refresh(link)
        return link

    async def unlink_task(
        self,
        approval_id: uuid.UUID,
        task_id: str,
    ) -> bool:
        """Remove a task link from an approval.

        Goes through ``_get_or_raise`` first, like ``link_task`` (#17043
        review): the unscoped chokepoint's whole point is that a
        company-scoped row 404s before any mutation, and this was the one
        method that queried ``TaskApprovalLink`` directly instead.
        """
        await self._get_or_raise(approval_id)
        stmt = select(TaskApprovalLink).where(
            TaskApprovalLink.approval_id == approval_id,
            TaskApprovalLink.task_id == task_id,
        )
        result = await self.session.execute(stmt)
        link = result.scalar_one_or_none()
        if link is None:
            return False
        await self.session.delete(link)
        await self.session.commit()
        return True

    # -- Queries -------------------------------------------------------

    async def get(self, approval_id: uuid.UUID) -> Approval | None:
        """Get an unscoped approval with comments and task links loaded.

        Never returns a company-scoped row (#17043): this service has no
        tenant context to authorize one, and its callers -- these API routes,
        ``chat_workflow`` -- never pass any. The LLC case reads/writes the
        same ``approvals`` table directly, through its own tenant-checked
        queries in ``llc/services/approval.py``, not through this class.
        """
        stmt = (
            select(Approval)
            .options(
                selectinload(Approval.comments),
                selectinload(Approval.task_links),
            )
            .where(Approval.id == approval_id, Approval.company_id.is_(None))
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_approvals(
        self,
        status: str | None = None,
        approval_type: str | None = None,
        workflow_id: str | None = None,
        agent_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        *,
        source: str | None = None,
        risk_tier: str | None = None,
        extra_where: tuple = (),
    ) -> List[Approval]:
        """List unscoped approvals with optional filters (see ``get``: never a company-scoped row)."""
        stmt = (
            select(Approval)
            .options(
                selectinload(Approval.comments),
                selectinload(Approval.task_links),
            )
            .where(Approval.company_id.is_(None))
            .order_by(Approval.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        filters = {
            Approval.status: status,
            Approval.approval_type: approval_type,
            Approval.workflow_id: workflow_id,
            Approval.requested_by_agent: agent_id,
            Approval.source: source,
            Approval.risk_tier: risk_tier,
        }
        for column, wanted in filters.items():
            if wanted:
                stmt = stmt.where(column == wanted)
        for clause in extra_where:
            stmt = stmt.where(clause)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    def visibility(viewer: str | None, is_admin: bool) -> tuple:
        """WHERE clauses limiting a read to the approvals *viewer* may see (#18413).

        One rule for every read route: an admin sees all; anyone else, never an admin-only source (#13421), sees rows
        whose ``owner_user`` is their username plus legacy unsourced rows with no owner, unless only an admin may
        approve what the row asks for: such a row names stored data, and a refusal stands (#24170). Company-scoped
        rows never reach this service (their reviewers use the tenant-checked ``llc`` routes).
        """
        if is_admin:
            return ()
        asked = func.coalesce(Approval.context["action"].astext, "")
        legacy = and_(Approval.source.is_(None), Approval.owner_user.is_(None), asked.not_in(admin_only_actions()))
        mine = or_(Approval.owner_user == viewer, legacy) if viewer else legacy
        return (and_(mine, open_to_non_admins_clause()),)

    async def get_visible(self, approval_id: uuid.UUID, *, viewer: str | None, is_admin: bool) -> Approval | None:
        """``get`` limited by ``visibility``: someone else's approval is None, same as a missing one."""
        approval = await self.get(approval_id)
        if approval is None or is_admin:
            return approval
        if is_restricted_source(approval.source):
            return None
        owned = approval.owner_user == viewer if viewer else False
        legacy = approval.source is None and approval.owner_user is None
        for_admins = action_needs_elevated_approver((approval.context or {}).get("action"))
        return approval if owned or (legacy and not for_admins) else None

    async def list_pending(
        self,
        *,
        viewer: str | None,
        is_admin: bool,
        source: str | None = None,
        risk_tier: str | None = None,
        limit: int,
        offset: int,
    ) -> List[Approval]:
        """Pending, unexpired, unscoped approvals the *viewer* may see -- the inbox query (#13421).

        Ownership (#18413, THREAT_MODEL s2): an admin sees all; anyone else sees the approvals
        whose ``owner_user`` is their username, plus the legacy unsourced gates that never had an
        owner. A sourced row with no owner matches nobody but an admin -- unknown is never unowned.
        A past ``expires_at`` is hidden (#18412) even before a sweeper has marked the row.
        """
        visible = [approval_unexpired_clause()]
        visible.extend(self.visibility(viewer, is_admin))
        return await self.list_approvals(
            status=ApprovalStatus.PENDING.value,
            limit=limit,
            offset=offset,
            source=source,
            risk_tier=risk_tier,
            extra_where=tuple(visible),
        )

    async def expire_stale(self) -> int:
        """Move every pending approval past ``expires_at`` to EXPIRED and resume its source (#18412).

        Each row is claimed by the same conditional UPDATE a decision uses, so a sweep racing a
        decision resumes the work exactly once. Returns the number expired.
        """
        stale = select(Approval.id).where(
            Approval.company_id.is_(None),
            Approval.status == ApprovalStatus.PENDING.value,
            Approval.expires_at.is_not(None),
            Approval.expires_at <= now_utc(),
        )
        expired = 0
        for approval_id in (await self.session.execute(stale)).scalars().all():
            if await self.expire_if_pending(approval_id) is not None:
                expired += 1
        return expired

    async def list_pending_for_workflow(
        self,
        workflow_id: str,
    ) -> List[Approval]:
        """Get all pending approvals for a workflow."""
        return await self.list_approvals(
            status=ApprovalStatus.PENDING.value,
            workflow_id=workflow_id,
        )

    # -- Internal helpers ----------------------------------------------

    async def _get_or_raise(
        self,
        approval_id: uuid.UUID,
    ) -> Approval:
        """Load an unscoped approval with relationships, or raise ValueError.

        Excludes a company-scoped row for the same reason as ``get`` above --
        this is the chokepoint every mutating method (approve/reject/
        request_revision/add_comment/link_task/unlink_task) goes through.
        """
        stmt = (
            select(Approval)
            .options(
                selectinload(Approval.comments),
                selectinload(Approval.task_links),
            )
            .where(Approval.id == approval_id, Approval.company_id.is_(None))
        )
        result = await self.session.execute(stmt)
        approval = result.scalar_one_or_none()
        if approval is None:
            raise ValueError(f"Approval {approval_id} not found")
        return approval

    async def _claim(
        self,
        approval_id: uuid.UUID,
        new_status: ApprovalStatus,
        decided_by: str | None,
        *,
        unexpired_only: bool = False,
    ) -> bool:
        """The shared atomic transition, on the unscoped queue; resume runs only for the winner."""
        return await claim_approval_transition(
            self.session, approval_id, new_status, decided_by, scope=None, unexpired_only=unexpired_only
        )

    async def withdraw(self, approval_id: uuid.UUID, by: str = "system") -> bool:
        """Withdraw a pending approval its source no longer needs decided; never resumes the source (#20917)."""
        if not await self._claim(approval_id, ApprovalStatus.WITHDRAWN, by):
            await self.session.rollback()
            return False
        await self.session.commit()
        await self._notify("approval_withdrawn", approval := await self._reload(approval_id))
        await release_declined_action(approval, self.session)
        return True

    async def expire_if_pending(self, approval_id: uuid.UUID) -> Approval | None:
        """Claim pending -> EXPIRED, commit, notify and resume; None when someone else decided first."""
        if not await self._claim(approval_id, ApprovalStatus.EXPIRED, None):
            await self.session.rollback()
            return None
        await self.session.commit()
        approval = await self._reload(approval_id)
        await self._notify("approval_expired", approval)
        logger.info("Approval %s expired", approval_id)
        await resume_decided_approval(approval, self.session)
        await release_declined_action(approval, self.session)
        return approval

    async def _reload(self, approval_id: uuid.UUID) -> Approval:
        """Re-read the row after a Core UPDATE, bypassing any stale identity-map state."""
        approval = await self._get_or_raise(approval_id)
        await self.session.refresh(approval)
        return approval

    async def _review_decider(self, approval_id: uuid.UUID, decider_id: uuid.UUID | None) -> None:
        """The action's check on who decides, in the transaction the transition commits: its locks hold until then."""
        approval = await self._get_or_raise(approval_id)
        approvable = ApprovalStatus.APPROVED.value in APPROVAL_TRANSITIONS.get(approval.status, ())
        if not approvable or is_approval_expired(approval):
            return  # no decision to review: ``_transition`` gives its usual error
        try:
            await review_decision(approval, self.session, decider_id)
        except Exception:
            await self.session.rollback()
            raise

    async def _transition(
        self,
        approval_id: uuid.UUID,
        new_status: ApprovalStatus,
        decided_by: str,
        comment: str | None,
        author_type: str,
    ) -> Approval:
        """Perform a status transition atomically; resume the source only for the winning caller."""
        current = await self._get_or_raise(approval_id)
        prior_status = current.status  # read now: a rollback below expires the instance
        if is_approval_expired(current):
            if prior_status == ApprovalStatus.PENDING.value:
                await self.expire_if_pending(approval_id)
            raise ValueError(f"Cannot transition: approval {approval_id} expired")
        if not await self._claim(approval_id, new_status, decided_by, unexpired_only=True):
            await self.session.rollback()
            raise ValueError(f"Cannot transition from {prior_status} to {new_status.value}")
        if comment:
            # author_type is the verified caller's, never a literal (#17056).
            self.session.add(
                ApprovalComment(approval_id=approval_id, author=decided_by, author_type=author_type, body=comment)
            )
        await self.session.commit()
        approval = await self._reload(approval_id)
        await self._notify(f"approval_{new_status.value}", approval)
        logger.info("Approval %s -> %s by %s", approval_id, new_status.value, decided_by)
        await resume_decided_approval(approval, self.session)
        await release_declined_action(approval, self.session)
        return approval

    async def _notify(
        self,
        event_type: str,
        approval: Approval,
    ) -> None:
        """Publish the notification: the approval on ``global``, its workflow identity on ``workflow:{id}``.

        A company-scoped approval goes to ``company:{id}`` instead of ``global``: only its members may subscribe.

        ``global`` reaches every authenticated client, so it carries no workflow id (#17354); a subscriber that is
        entitled to a workflow reads those two fields from that workflow's own channel.
        """
        try:
            from events.bus import PersistStrategy, publish_event

            if is_restricted_source(approval.source):  # ``global`` reaches every client: only say a row moved
                await publish_event(
                    "global",
                    event_type=event_type,
                    payload={"approval_id": str(approval.id), "status": approval.status},
                    persist=PersistStrategy.BOTH,
                )
                return
            await publish_event(
                "global" if approval.company_id is None else f"company:{approval.company_id}",
                event_type=event_type,
                payload={
                    "approval_id": str(approval.id),
                    "title": approval.title,
                    "approval_type": approval.approval_type,
                    "status": approval.status,
                    "requested_by_agent": approval.requested_by_agent,
                    "decided_by_user": approval.decided_by_user,
                    "source": approval.source,
                    "risk_tier": approval.risk_tier,
                    "expires_at": approval.expires_at.isoformat() if approval.expires_at else None,
                },
                persist=PersistStrategy.BOTH,
            )
            if approval.workflow_id:
                await publish_event(
                    f"workflow:{approval.workflow_id}",
                    event_type=event_type,
                    payload={
                        "approval_id": str(approval.id),
                        "status": approval.status,
                        "workflow_id": approval.workflow_id,
                        "workflow_step": approval.workflow_step,
                    },
                    persist=PersistStrategy.BOTH,
                )
        except Exception as exc:
            logger.warning(
                "Failed to publish %s notification: %s",
                event_type,
                exc,
            )
