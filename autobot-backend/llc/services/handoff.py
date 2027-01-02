# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC HandoffService — bi-directional work item handoff (GH#8231, GH#8232)."""

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Coroutine, Dict, List, Optional, Set

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.env_utils import env_int
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import delete_if_holder, delete_if_value
from autobot_shared.time_utils import utc_timestamp

from ..exceptions import PublicMessageMixin
from ..kb.handoff_brief import HandoffBriefGenerator
from ..models.activity import ActorType
from ..models.enums import ActivityEventType, AssigneeType, WorkItemStatus, WorkItemType
from ..models.work_item import LLCWorkItem
from .accessors import get_review_gate_service, get_work_item_service
from .actor import audit
from .agent_reference import agent_reference
from .base import LLCServiceBase
from .commit_publish import publish_after_commit, run_after_commit
from .company_os.errors import CompanyOsNotFound
from .handoff_person import PersonReviewHandoff
from .wake_events import wake_for_item_changes
from .work_item_own_task import InvalidTransition, checkout_fence_key, locked_item_query, release_agent_fence

try:
    from user_management.database import get_async_session_factory
except ImportError:  # pragma: no cover — not available in unit-test environment
    get_async_session_factory = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_NOTIFICATION_CHANNEL_PREFIX = "llc:notifications:"
_LLC_H2A_BRIEF_CACHE_TTL = env_int("AUTOBOT_LLC_H2A_BRIEF_CACHE_TTL", 86400)


class HandoffNotAuthorized(PublicMessageMixin, Exception):
    """Raised when the human does not hold the item. Public: the holder named is a member of the caller's company."""


class HandoffNotAllowed(PublicMessageMixin, Exception):
    """Raised when the agent does not hold the checkout lock."""


class ReviewerLacksRole(HandoffNotAllowed):
    """Raised when the reviewer does not hold the ``reviewer_role`` the item type's review-gate policy names (#21588).

    Public: the message names only the role the policy requires and the reviewer the caller supplied.
    """


@dataclass
class HandoffAttachment:
    attachment_id: str
    filename: str
    content: str
    mime_type: Optional[str] = None


@dataclass
class HandoffResult:
    work_item_id: str
    target_agent_id: str
    kb_doc_ids: List[str] = field(default_factory=list)
    review_brief: Dict[str, Any] = field(default_factory=dict)


class HandoffService(PersonReviewHandoff, LLCServiceBase):
    """Bi-directional work item handoff (human↔agent)."""

    _DRAIN_TIMEOUT_SECONDS = 10

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._background_tasks: Set[asyncio.Task[Any]] = set()

    async def shutdown(self) -> None:
        """Drain pending background brief-generation tasks on server shutdown (GH#8651)."""
        pending = {t for t in self._background_tasks if not t.done()}
        if not pending:
            return
        logger.info("HandoffService.shutdown: draining %d background task(s)", len(pending))
        done, still_pending = await asyncio.wait(pending, timeout=self._DRAIN_TIMEOUT_SECONDS)
        if still_pending:
            logger.warning(
                "HandoffService.shutdown: %d task(s) did not finish within %ds — cancelling",
                len(still_pending),
                self._DRAIN_TIMEOUT_SECONDS,
            )
            for task in still_pending:
                task.cancel()
            await asyncio.gather(*still_pending, return_exceptions=True)
        logger.info("HandoffService.shutdown: drained %d task(s)", len(done))

    async def human_to_agent(
        self,
        session: AsyncSession,
        *,
        work_item_id: str,
        target_agent_id: str,
        user_id: str,
        company_id: str,
        human_notes: str,
        user_display: str = "",
        attachments: Optional[List[HandoffAttachment]] = None,
    ) -> HandoffResult:
        item = await self._get_and_validate_human(session, work_item_id, user_id)
        kb_doc_ids = await self._ingest_kb(work_item_id, user_id, human_notes, attachments or [])
        review_brief: Dict[str, Any] = {
            "handed_off_by": user_display or user_id,
            "notes": human_notes,
            "kb_indexed": bool(kb_doc_ids),
        }
        item.status = WorkItemStatus.READY
        item.assignee_type = AssigneeType.AGENT.value
        item.assignee_agent_id = uuid.UUID(target_agent_id)
        item.assignee_user_id = None
        item.checkout_run_id = None
        item.checkout_locked_at = None
        item.review_brief = review_brief
        item.version += 1
        await wake_for_item_changes(session, item)  # #19582: the handoff assigns it to the agent
        await session.flush()
        # The audit row goes first: if it fails the caller rolls the database back. The fence drop, the
        # notification and the brief task cannot be rolled back, so each waits for the caller's commit (#21589).
        await self._record_h2a_activity(session, company_id, user_id, work_item_id, target_agent_id)
        await run_after_commit(
            session, lambda: self._release_redis_key(work_item_id, user_id), f"release checkout fence of {work_item_id}"
        )
        await self._publish_h2a_notification(session, company_id, target_agent_id, work_item_id)
        brief = dict(
            work_item_id=work_item_id,
            target_agent_id=target_agent_id,
            company_id=company_id,
            project_id=str(item.project_id) if item.project_id else None,
            work_item_title=item.title,
            human_notes=human_notes,
        )
        await run_after_commit(
            session,
            lambda: self._spawn(self._generate_and_update_h2a_brief_async(**brief)),
            f"generate handoff brief of {work_item_id}",
        )
        return HandoffResult(
            work_item_id=work_item_id, target_agent_id=target_agent_id, kb_doc_ids=kb_doc_ids, review_brief=review_brief
        )

    async def agent_to_human(
        self,
        session: AsyncSession,
        work_item_id: str,
        agent_id: str,
        reviewer_user_id: str,
        company_id: str,
        agent_notes: Optional[str] = None,
    ) -> LLCWorkItem:
        item = await self._get_agent_held(session, work_item_id, agent_id, company_id)
        self._refuse_finished(item)
        await self._assert_reviewer_holds_role(session, item, company_id, reviewer_user_id)
        brief = self._generate_brief(item, agent_notes)
        run_id = self._stamp_in_review(item, reviewer_user_id, brief)
        await session.flush()
        # Audit first: a failed audit rolls the database back. The fence drop, the notification and the
        # brief task cannot be taken back, so each waits for the caller's commit (#21589).
        await self._record_a2h_activity(session, company_id, agent_id, reviewer_user_id, work_item_id, brief)
        await run_after_commit(  # the same agent's next checkout carries another generation and keeps its fence
            session,
            lambda: release_agent_fence(work_item_id, agent_id, run_id),
            f"release checkout fence of {work_item_id}",
        )
        await self._publish_a2h_notification(session, company_id, work_item_id, reviewer_user_id, brief)
        await self._queue_a2h_brief(session, item, work_item_id, agent_id, company_id, agent_notes)
        return item

    async def _get_agent_held(
        self, session: AsyncSession, work_item_id: str, agent_id: str, company_id: str
    ) -> LLCWorkItem:
        """Lock the item's row; refuse unless *agent_id* holds it."""
        await session.flush()  # the webhook's PR link is still pending, and the fresh read would drop it
        result = await session.execute(locked_item_query(work_item_id, company_id))
        item = result.scalar_one_or_none()
        if item is None:
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")
        if item.assignee_agent_id is None or str(item.assignee_agent_id) != agent_id:
            who = await agent_reference(session, company_id, agent_id)
            raise HandoffNotAllowed(f"Agent {who} does not hold checkout for work item {work_item_id}")
        return item

    @staticmethod
    def _stamp_in_review(item: LLCWorkItem, reviewer_user_id: str, brief: Dict[str, Any]) -> Optional[str]:
        """Hand the locked row to its reviewer and clear the checkout; returns the checkout generation it cleared.

        The run id is read here, under the row lock and before it is cleared, so the fence drop names THIS checkout.
        """
        item.status = WorkItemStatus.IN_REVIEW
        item.reviewer_user_id = uuid.UUID(reviewer_user_id)
        item.review_brief = brief
        item.assignee_type = AssigneeType.USER.value
        item.assignee_agent_id = None
        item.assignee_user_id = uuid.UUID(reviewer_user_id)
        run_id = item.checkout_run_id
        item.checkout_run_id = None
        item.checkout_locked_at = None
        item.version += 1
        return run_id

    async def _queue_a2h_brief(
        self,
        session: AsyncSession,
        item: LLCWorkItem,
        work_item_id: str,
        agent_id: str,
        company_id: str,
        agent_notes: Optional[str],
    ) -> None:
        """Generate the KB-powered review brief once the handoff commits (#21589)."""
        generation = dict(
            work_item_id=work_item_id,
            agent_id=agent_id,
            company_id=company_id,
            project_id=str(item.project_id) if item.project_id else None,
            work_item_title=item.title,
            work_item_description=item.description or "",
            agent_notes=agent_notes,
        )
        await run_after_commit(
            session,
            lambda: self._spawn(self._generate_and_update_brief_async(**generation)),
            f"generate handoff brief of {work_item_id}",
        )

    async def approve(
        self, session: AsyncSession, work_item_id: str, reviewer_user_id: str, company_id: str
    ) -> LLCWorkItem:
        result = await session.execute(
            select(LLCWorkItem).where(LLCWorkItem.id == uuid.UUID(work_item_id)).with_for_update()
        )
        item = result.scalar_one_or_none()
        if item is None:
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")
        self._assert_reviewer(item, reviewer_user_id)
        self._assert_in_review(item)
        await self._assert_reviewer_holds_role(session, item, company_id, reviewer_user_id)  # demoted since the handoff
        # The one done path (#21590): the allowed-transition rule, the completion audit row, the artifact ingest,
        # the fence and the workspace release. A reviewer is a person, so the review gate never holds the finish.
        await get_work_item_service().transition_status(
            session, work_item_id, WorkItemStatus.DONE, company_id=company_id, acting_user=uuid.UUID(reviewer_user_id)
        )
        await audit(
            self.activity_log,
            session,
            company_id=company_id,
            actor_type=ActorType.USER,
            actor_id=reviewer_user_id,
            event_type=ActivityEventType.WORK_ITEM_REVIEW_APPROVED,
            entity_type="work_item",
            entity_id=work_item_id,
            after={"status": WorkItemStatus.DONE.value, "completed_at": item.completed_at.isoformat()},
        )
        return item

    async def request_changes(
        self,
        session: AsyncSession,
        work_item_id: str,
        reviewer_user_id: str,
        company_id: str,
        change_request: str,
        return_to_agent_id: Optional[str] = None,
    ) -> LLCWorkItem:
        result = await session.execute(
            select(LLCWorkItem).where(LLCWorkItem.id == uuid.UUID(work_item_id)).with_for_update()
        )
        item = result.scalar_one_or_none()
        if item is None:
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")
        self._assert_reviewer(item, reviewer_user_id)
        item.status = WorkItemStatus.IN_PROGRESS
        item.reviewer_user_id = None
        item.review_brief = None
        item.assignee_type = AssigneeType.AGENT.value if return_to_agent_id else None
        item.assignee_agent_id = uuid.UUID(return_to_agent_id) if return_to_agent_id else None
        item.assignee_user_id = None
        item.version += 1
        await wake_for_item_changes(session, item)  # #19582: handed back to the agent
        await session.flush()
        from ..models.work_item import LLCWorkItemComment

        comment = LLCWorkItemComment(
            id=uuid.uuid4(),
            company_id=uuid.UUID(company_id),
            work_item_id=uuid.UUID(work_item_id),
            body=change_request,
            author_user_id=uuid.UUID(reviewer_user_id),
        )
        session.add(comment)
        await session.flush()
        await audit(
            self.activity_log,
            session,
            company_id=company_id,
            actor_type=ActorType.USER,
            actor_id=reviewer_user_id,
            event_type=ActivityEventType.WORK_ITEM_REVIEW_CHANGES_REQUESTED,
            entity_type="work_item",
            entity_id=work_item_id,
            after={"status": WorkItemStatus.IN_PROGRESS.value, "assignee_agent_id": return_to_agent_id},
            metadata={"change_request": change_request},
        )
        return item

    async def get_brief(self, session: AsyncSession, work_item_id: str) -> Optional[Dict[str, Any]]:
        result = await session.execute(select(LLCWorkItem).where(LLCWorkItem.id == uuid.UUID(work_item_id)))
        item = result.scalar_one_or_none()
        if item is None:
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")
        return item.review_brief

    async def _get_and_validate_human(self, session: AsyncSession, work_item_id: str, user_id: str) -> LLCWorkItem:
        result = await session.execute(
            select(LLCWorkItem).where(LLCWorkItem.id == uuid.UUID(work_item_id)).with_for_update()
        )
        item = result.scalar_one_or_none()
        if item is None:
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")
        holder_user_id = str(item.assignee_user_id) if item.assignee_user_id else None
        if item.assignee_type != AssigneeType.USER.value or holder_user_id != user_id:
            raise HandoffNotAuthorized(
                f"User {user_id} does not hold work item {work_item_id} (current holder: {holder_user_id!r}, type: {item.assignee_type!r})"  # noqa: E501
            )
        return item

    async def _ingest_kb(
        self, work_item_id: str, user_id: str, human_notes: str, attachments: List[HandoffAttachment]
    ) -> List[str]:
        from ..kb.work_item_kb import WorkItemKB

        kb = WorkItemKB()
        doc_ids: List[str] = []
        if human_notes.strip():
            doc_id = await kb.ingest_notes(work_item_id=work_item_id, notes=human_notes, source_user_id=user_id)
            doc_ids.append(doc_id)
        for att in attachments:
            doc_id = await kb.ingest_attachment(
                work_item_id=work_item_id,
                attachment_id=att.attachment_id,
                filename=att.filename,
                content=att.content,
                mime_type=att.mime_type,
            )
            if doc_id:
                doc_ids.append(doc_id)
        return doc_ids

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        """Run *coro* as a background task the service drains on shutdown."""
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _release_redis_key(self, work_item_id: str, user_id: str) -> None:
        redis = await get_async_redis_client()
        if redis is None:
            return
        key = checkout_fence_key(work_item_id)
        # Two atomic compare-and-deletes, never a client-side GET then DEL: a fence re-taken in that gap would be
        # deleted. ``user:<id>`` is what claim_human writes, so it goes first. The bare ``<id>`` is the legacy form,
        # matched exactly: a tagged ``<id>#<run>`` is an agent's checkout, never this person's.
        if not await delete_if_holder(redis, key, f"user:{user_id}"):
            await delete_if_value(redis, key, user_id)

    async def _publish_h2a_notification(
        self, session: AsyncSession, company_id: str, target_agent_id: str, work_item_id: str
    ) -> None:
        message = {
            "event_type": "work_item.handoff_ready",
            "work_item_id": work_item_id,
            "target_agent_id": target_agent_id,
            "has_human_handoff_context": True,
        }
        await publish_after_commit(session, f"{_NOTIFICATION_CHANNEL_PREFIX}{company_id}", message)

    async def _publish_a2h_notification(
        self, session: AsyncSession, company_id: str, work_item_id: str, reviewer_user_id: str, brief: Dict[str, Any]
    ) -> None:
        message = {
            "event_type": "work_item.handoff",
            "work_item_id": work_item_id,
            "reviewer_user_id": reviewer_user_id,
            "brief_title": brief.get("title"),
            "brief_identifier": brief.get("identifier"),
        }
        await publish_after_commit(session, f"{_NOTIFICATION_CHANNEL_PREFIX}{company_id}", message)

    async def _record_a2h_activity(
        self,
        session: AsyncSession,
        company_id: str,
        agent_id: str,
        reviewer_user_id: str,
        work_item_id: str,
        brief: Dict[str, Any],
    ) -> None:
        await audit(
            self.activity_log,
            session,
            company_id=company_id,
            actor_type=ActorType.AGENT,
            actor_id=agent_id,
            event_type=ActivityEventType.WORK_ITEM_HANDOFF,
            entity_type="work_item",
            entity_id=work_item_id,
            after={"status": WorkItemStatus.IN_REVIEW.value, "reviewer_user_id": reviewer_user_id},
            metadata={"brief": brief},
        )

    async def _record_h2a_activity(
        self, session: AsyncSession, company_id: str, user_id: str, work_item_id: str, target_agent_id: str
    ) -> None:
        await audit(
            self.activity_log,
            session,
            company_id=company_id,
            actor_type="user",
            actor_id=user_id,
            event_type=ActivityEventType.WORK_ITEM_ASSIGNED,
            entity_type="work_item",
            entity_id=work_item_id,
            after={
                "assignee_type": AssigneeType.AGENT.value,
                "assignee_agent_id": target_agent_id,
                "status": WorkItemStatus.READY.value,
                "has_human_handoff_context": True,
            },
        )

    async def _generate_and_update_brief_async(
        self,
        work_item_id: str,
        agent_id: str,
        company_id: str,
        project_id: Optional[str],
        work_item_title: str,
        work_item_description: str,
        agent_notes: Optional[str],
    ) -> None:
        """Background task: generate KB-powered brief and persist it (GH#8239)."""
        try:
            generator = HandoffBriefGenerator()
            brief = await generator.generate_agent_to_human_brief(
                work_item_id=work_item_id,
                agent_id=agent_id,
                company_id=company_id,
                project_id=project_id,
                work_item_title=work_item_title,
                work_item_description=work_item_description,
            )
            if agent_notes:
                brief["agent_notes"] = agent_notes
            async with get_async_session_factory()() as session:
                result = await session.execute(
                    select(LLCWorkItem).where(LLCWorkItem.id == uuid.UUID(work_item_id)).with_for_update()
                )
                item = result.scalar_one_or_none()
                if item is not None and item.status == WorkItemStatus.IN_REVIEW:
                    item.review_brief = brief
                    item.version += 1
                    await session.commit()
                    logger.debug("KB brief updated for work_item %s", work_item_id)
                elif item is not None:
                    logger.debug(
                        "Skipping brief update for work_item %s: status changed to %s (not IN_REVIEW)",
                        work_item_id,
                        item.status,
                    )
        except Exception:
            logger.exception("Background brief generation failed for work_item %s (non-fatal)", work_item_id)

    async def _generate_and_update_h2a_brief_async(
        self,
        work_item_id: str,
        target_agent_id: str,
        company_id: str,
        project_id: Optional[str],
        work_item_title: str,
        human_notes: str,
    ) -> None:
        """Background task: generate KB-powered H2A brief, persist to DB and cache in Redis (GH#8239).

        Writes the KB-enhanced brief to work_items.review_brief so it is returned
        by GET /api/llc/work-items/{id}/handoff-brief when the assigned agent reads it.
        Also caches in Redis for low-latency repeated reads.
        """
        try:
            generator = HandoffBriefGenerator()
            brief = await generator.generate_human_to_agent_brief(
                work_item_id=work_item_id,
                human_notes=human_notes,
                company_id=company_id,
                project_id=project_id,
                work_item_title=work_item_title,
            )

            # Persist to DB so the agent receives the KB-enhanced brief (not just the sync stub)
            async with get_async_session_factory()() as session:
                result = await session.execute(
                    select(LLCWorkItem).where(LLCWorkItem.id == uuid.UUID(work_item_id)).with_for_update()
                )
                item = result.scalar_one_or_none()
                if (
                    item is not None
                    and item.status in (WorkItemStatus.READY, WorkItemStatus.IN_PROGRESS)
                    and str(item.assignee_agent_id) == target_agent_id
                ):
                    item.review_brief = brief
                    item.version += 1
                    await session.commit()
                    logger.debug("H2A KB brief persisted for work_item %s (agent %s)", work_item_id, target_agent_id)
                elif item is not None:
                    logger.debug(
                        "Skipping H2A brief DB update for work_item %s: status=%s assignee=%s",
                        work_item_id,
                        item.status,
                        item.assignee_agent_id,
                    )

            # Also cache in Redis for fast repeated access
            redis = await get_async_redis_client()
            if redis is not None:
                import json as _json

                key = f"llc:h2a_brief:{work_item_id}:{target_agent_id}"
                await redis.set(key, _json.dumps(brief), ex=_LLC_H2A_BRIEF_CACHE_TTL)
                logger.debug("H2A brief cached in Redis for work_item %s (agent %s)", work_item_id, target_agent_id)
        except Exception:
            logger.exception("Background H2A brief generation failed for work_item %s (non-fatal)", work_item_id)

    def _generate_brief(self, item: LLCWorkItem, agent_notes: Optional[str]) -> Dict[str, Any]:
        comment_excerpts = [
            {
                "author_agent_id": str(c.author_agent_id) if c.author_agent_id else None,
                "author_user_id": str(c.author_user_id) if c.author_user_id else None,
                "excerpt": c.body[:200],
            }
            for c in (item.comments or [])
        ]
        return {
            "work_item_id": str(item.id),
            "identifier": item.identifier,
            "title": item.title,
            "type": item.type.value if hasattr(item.type, "value") else item.type,
            "status_before_handoff": item.status.value if hasattr(item.status, "value") else item.status,
            "priority": item.priority.value if hasattr(item.priority, "value") else item.priority,
            "description_excerpt": (item.description or "")[:500],
            "acceptance_criteria": item.acceptance_criteria or [],
            "comment_count": len(item.comments or []),
            "recent_comments": comment_excerpts[-5:],
            "agent_notes": agent_notes,
            "generated_at": utc_timestamp(),
            "generator": "stub-phase4",
        }

    async def _assert_reviewer_holds_role(
        self, session: AsyncSession, item: LLCWorkItem, company_id: str, reviewer_user_id: str
    ) -> None:
        """Refuse a reviewer who lacks the role the item type's review-gate policy names (#21588)."""
        role = await get_review_gate_service().missing_reviewer_role(
            session, company_id, WorkItemType(item.type), reviewer_user_id
        )
        if role is not None:
            raise ReviewerLacksRole(f"Reviewer {reviewer_user_id} does not hold the {role!r} role this review requires")

    @staticmethod
    def _assert_in_review(item: LLCWorkItem) -> None:
        """Only an item waiting on its reviewer can be approved, whoever the reviewer is (#21632)."""
        if item.status != WorkItemStatus.IN_REVIEW:
            raise InvalidTransition(
                f"Work item {item.id} is {WorkItemStatus(item.status).value}, not in_review: "
                "only an item in review can be approved"
            )

    def _assert_reviewer(self, item: LLCWorkItem, reviewer_user_id: str) -> None:
        if item.reviewer_user_id is None or str(item.reviewer_user_id) != reviewer_user_id:
            raise HandoffNotAllowed(f"User {reviewer_user_id} is not the reviewer for work item {item.id}")


__all__ = ["HandoffService", "HandoffAttachment", "HandoffResult", "HandoffNotAuthorized", "HandoffNotAllowed"]

HandoffError = HandoffNotAllowed  # backward compat alias for GH#8234
