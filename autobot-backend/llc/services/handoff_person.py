# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A person hands a work item no agent holds to a named reviewer (#21645), and no finished item is handed over."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from ..models.enums import ActivityEventType, WorkItemStatus
from ..models.work_item import LLCWorkItem
from .accessors import get_work_item_service
from .actor import audit, resolve_actor
from .authz import is_company_member
from .commit_publish import run_after_commit
from .company_os.errors import CompanyOsNotFound
from .work_item_own_task import _WAITING_ON_REVIEWER, InvalidTransition, claim_conflict_holder, locked_item_query

_AGENT_HOLDS_IT = "An agent holds this work item now; hand it off again"
_CLAIMED_BY_ANOTHER = (
    "Another person has claimed this work item: only they, or an owner, lead or admin of the company, "
    "can hand it to review"
)


class PersonReviewHandoff:
    """The part of ``HandoffService`` for items with no agent; it uses that class's stamp and side effects."""

    if TYPE_CHECKING:  # provided by HandoffService and its base
        activity_log: Any
        _assert_reviewer_holds_role: Callable[..., Awaitable[None]]
        _generate_brief: Callable[..., dict]
        _stamp_in_review: Callable[..., Optional[str]]
        _release_redis_key: Callable[..., Awaitable[None]]
        _publish_a2h_notification: Callable[..., Awaitable[None]]

    async def person_to_human(
        self,
        session: AsyncSession,
        work_item_id: str,
        *,
        reviewer_user_id: str,
        company_id: str,
        acting_user: Optional[uuid.UUID],
        may_take_over: bool = False,
        notes: Optional[str] = None,
    ) -> LLCWorkItem:
        """Put the item in review with *reviewer_user_id* named, under its row lock.

        The status rules are the generic move's. An item already in review with no reviewer may be given one.
        An item another person has claimed is theirs to submit, unless the caller *may_take_over* (an owner, lead
        or admin), who may also hand off a blocked item and replace a reviewer.
        """
        item = await self._load_for_person(session, work_item_id, company_id)
        if item.assignee_agent_id is not None:
            raise InvalidTransition(_AGENT_HOLDS_IT)
        if not may_take_over and claim_conflict_holder(item, str(acting_user)):
            raise InvalidTransition(_CLAIMED_BY_ANOTHER)
        await self._assert_status_allows_review(session, item, company_id, acting_user, may_take_over)
        await self._assert_reviewer_holds_role(session, item, company_id, reviewer_user_id)
        claimed_by = str(item.assignee_user_id) if item.checkout_locked_at and item.assignee_user_id else None
        brief = self._generate_brief(item, notes)
        replaced = str(item.reviewer_user_id) if item.reviewer_user_id else None
        self._stamp_in_review(item, reviewer_user_id, brief)
        await session.flush()
        await self._record_person_handoff(session, company_id, acting_user, item, brief, replaced)
        if claimed_by:
            await run_after_commit(
                session,
                lambda: self._release_redis_key(work_item_id, claimed_by),
                f"release checkout fence of {work_item_id}",
            )
        await self._publish_a2h_notification(session, company_id, work_item_id, reviewer_user_id, brief)
        return item

    async def assert_may_enter_review(
        self,
        session: AsyncSession,
        work_item_id: str,
        company_id: str,
        acting_user: Optional[uuid.UUID],
        may_take_over: bool,
    ) -> None:
        """A person's handoff of an agent's item follows the status rules; the row lock holds for the handoff."""
        item = await self._load_for_person(session, work_item_id, company_id)
        await self._assert_status_allows_review(session, item, company_id, acting_user, may_take_over)

    async def _load_for_person(self, session: AsyncSession, work_item_id: str, company_id: str) -> LLCWorkItem:
        result = await session.execute(locked_item_query(work_item_id, company_id))
        item = result.scalar_one_or_none()
        if item is None:
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")
        return item

    async def _assert_status_allows_review(
        self,
        session: AsyncSession,
        item: LLCWorkItem,
        company_id: str,
        acting_user: Optional[uuid.UUID],
        may_take_over: bool,
    ) -> None:
        self._refuse_finished(item)
        if item.status == WorkItemStatus.IN_REVIEW:
            named = item.reviewer_user_id
            # A reviewer who has left the company can no longer decide, so another may be named.
            if not may_take_over and named not in (None, acting_user):
                if await is_company_member(session, company_id, str(named)):
                    raise InvalidTransition(_WAITING_ON_REVIEWER)
            return
        if may_take_over and item.status == WorkItemStatus.BLOCKED:
            return  # an agent sets its item blocked when a person has to hand it off
        get_work_item_service()._check_move(item, acting_user, WorkItemStatus.IN_REVIEW)

    @staticmethod
    def _refuse_finished(item: LLCWorkItem) -> None:
        """A done or cancelled item is reopened first; a handoff never pulls it into review."""
        if item.status in (WorkItemStatus.DONE, WorkItemStatus.CANCELLED):
            raise InvalidTransition(f"Work item {item.id} is {WorkItemStatus(item.status).value}: reopen it first")

    async def _record_person_handoff(
        self,
        session: AsyncSession,
        company_id: str,
        acting_user: Optional[uuid.UUID],
        item: LLCWorkItem,
        brief: dict,
        replaced: Optional[str],
    ) -> None:
        who = resolve_actor(agent_id=None, user_id=str(acting_user) if acting_user else None)
        await audit(
            self.activity_log,
            session,
            company_id=company_id,
            actor_type=who.type,
            actor_id=who.id,
            event_type=ActivityEventType.WORK_ITEM_HANDOFF,
            entity_type="work_item",
            entity_id=str(item.id),
            before={"reviewer_user_id": replaced},
            after={"status": WorkItemStatus(item.status).value, "reviewer_user_id": str(item.reviewer_user_id)},
            metadata={**(who.metadata() or {}), "brief": brief},
        )
