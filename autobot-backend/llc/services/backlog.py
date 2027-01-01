# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""LLC BacklogService — priority-ordered backlog queries and bulk sprint assignment (GH#8222).

Priority ordering is CRITICAL > HIGH > MEDIUM > LOW, implemented via a SQL CASE
expression so the DB handles sorting rather than Python.  Bulk sprint assignment
is done in a single UPDATE … WHERE id = ANY(:ids) to avoid N round-trips.

Bulk reorder (GH#9861): assigns ``backlog_position`` values 0..n-1 based on a
caller-supplied ordered list of work_item_ids.  Items not in the list are left
unchanged (sparse positions are intentional — callers can supply partial lists).
"""

import logging
import uuid
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.ssot_constants import QueryDefaults

from ..models.enums import ActivityEventType, WorkItemStatus, WorkItemType
from ..models.work_item import LLCWorkItem
from .actor import audit, resolve_actor
from .base import LLCServiceBase
from .work_item_queue import backlog_order
from .work_item_references import require_company_sprint

logger = logging.getLogger(__name__)

# #15905: the rank and the ordering live in `work_item_queue` because
# `checkout_next` needs the same ones. Two copies of this rule would drift the
# first time a priority is added to the enum and ranked in only one of them —
# and the symptom would be an agent working items in a different order from the
# one an owner sees, with the reorder appearing to have done nothing.


def _assign_sprint_stmt(parsed_ids: List[uuid.UUID], company_id: str, sprint_id: str):
    """The sprint-assign UPDATE, returning the ids of the rows it matched."""
    return (
        update(LLCWorkItem)
        .where(
            LLCWorkItem.id.in_(parsed_ids),
            LLCWorkItem.company_id == uuid.UUID(company_id),
        )
        .values(sprint_id=uuid.UUID(sprint_id))
        .returning(LLCWorkItem.id)
        .execution_options(synchronize_session=False)
    )


def _dedupe_ids(ordered_ids: List[str]) -> List[uuid.UUID]:
    """Parse ids, keeping the first occurrence so positions 0..n-1 stay contiguous and the counts are correct."""
    seen: set = set()
    deduped_ids: List[uuid.UUID] = []
    for wid in ordered_ids:
        uid = uuid.UUID(wid)
        if uid not in seen:
            seen.add(uid)
            deduped_ids.append(uid)
    return deduped_ids


class BacklogService(LLCServiceBase):
    """Backlog-specific queries: filtered list, pagination, bulk sprint assign."""

    async def _audit(
        self,
        session: AsyncSession,
        company_id: str,
        event: ActivityEventType,
        entity: tuple[str, str],
        actor: tuple[Optional[str], Optional[str]],
        after: Dict[str, object],
    ) -> None:
        """One summary row per bulk operation, in the caller's transaction (#20101).

        ``entity`` is ``(entity_type, entity_id)``; ``actor`` is ``(user_id, agent_id)``.
        """
        who = resolve_actor(agent_id=actor[1], user_id=actor[0])
        await audit(
            self.activity_log,
            session,
            company_id=company_id,
            actor_type=who.type,
            actor_id=who.id,
            event_type=event,
            entity_type=entity[0],
            entity_id=entity[1],
            after=after,
            metadata=who.metadata(),
        )

    async def _audit_assigned(
        self,
        session: AsyncSession,
        company_id: str,
        sprint_id: str,
        assigned_ids: List[uuid.UUID],
        actor: tuple[Optional[str], Optional[str]],
    ) -> None:
        """Sprint-assign summary row; it lists only the rows the UPDATE matched, not the requested ids."""
        if not assigned_ids:
            return
        after = {"work_item_ids": [str(i) for i in assigned_ids], "updated": len(assigned_ids)}
        event, entity = ActivityEventType.SPRINT_ITEM_ADDED, ("llc_sprint", sprint_id)
        await self._audit(session, company_id, event, entity, actor, after)

    async def _audit_reordered(
        self,
        session: AsyncSession,
        company_id: str,
        written_ids: List[uuid.UUID],
        unknown_count: int,
        actor: tuple[Optional[str], Optional[str]],
    ) -> None:
        """Backlog-reorder summary row listing the rows written."""
        after = {"ordered_ids": [str(i) for i in written_ids], "unknown_count": unknown_count}
        event, entity = ActivityEventType.BACKLOG_REORDERED, ("llc_backlog", company_id)
        await self._audit(session, company_id, event, entity, actor, after)

    async def list_backlog(
        self,
        session: AsyncSession,
        company_id: str,
        *,
        project_id: Optional[str] = None,
        status: Optional[WorkItemStatus] = None,
        type: Optional[WorkItemType] = None,
        sprint_id: Optional[str] = None,
        limit: int = QueryDefaults.DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> Tuple[Sequence[LLCWorkItem], int]:
        """Return (items, total_count) matching filters, ordered by priority then created_at."""
        q = select(LLCWorkItem).where(LLCWorkItem.company_id == uuid.UUID(company_id))

        if project_id:
            q = q.where(LLCWorkItem.project_id == uuid.UUID(project_id))
        if status:
            q = q.where(LLCWorkItem.status == status)
        if type:
            q = q.where(LLCWorkItem.type == type)
        if sprint_id:
            q = q.where(LLCWorkItem.sprint_id == uuid.UUID(sprint_id))
        else:
            # Default backlog view: items not yet assigned to any sprint
            q = q.where(LLCWorkItem.sprint_id.is_(None))

        count_q = select(func.count()).select_from(q.subquery())
        total = (await session.execute(count_q)).scalar_one()

        # Order by explicit backlog_position, then priority rank, then creation
        # date. This makes bulk_reorder's writes observable in list responses (H3).
        #
        # #15963: the `nulls_last` in `backlog_order()` is DEAD, and the sentence
        # that used to be here claimed the opposite. The column is
        # `nullable=False` with `server_default="0"` and `bulk_reorder` assigns
        # `0..n-1`, so no row is ever NULL: items never reordered sit at 0 and
        # sort AHEAD of anything reordered to position >= 1. #15964 corrected
        # half of this comment and left the rest — the same neighbour miss the
        # correction was about.
        q = q.order_by(*backlog_order()).limit(limit).offset(offset)
        rows = (await session.execute(q)).scalars().all()
        return rows, total

    async def bulk_assign_sprint(
        self,
        session: AsyncSession,
        company_id: str,
        work_item_ids: List[str],
        sprint_id: str,
        *,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> int:
        """Assign all given work items to a sprint in one UPDATE.

        Returns the number of rows actually updated.  Items that don't belong to
        company_id are silently excluded (safety guard); a sprint that doesn't is a 404 (#23960).
        """
        if not work_item_ids:
            return 0

        parsed_ids = [uuid.UUID(wid) for wid in work_item_ids]
        await require_company_sprint(session, company_id, sprint_id)
        stmt = _assign_sprint_stmt(parsed_ids, company_id, sprint_id)
        assigned_ids = [row[0] for row in (await session.execute(stmt)).all()]
        await session.flush()
        updated = len(assigned_ids)
        await self._audit_assigned(session, company_id, sprint_id, assigned_ids, (actor_user_id, actor_agent_id))
        logger.info(
            "bulk_assign_sprint: %d/%d items assigned to sprint %s for company %s",
            updated,
            len(parsed_ids),
            sprint_id,
            company_id,
        )
        return updated

    @staticmethod
    async def _write_positions(session: AsyncSession, ids: List[uuid.UUID], owned: set) -> List[uuid.UUID]:
        """Set each owned item's position to its index in *ids*; returns the written ids in that order."""
        positions = [(LLCWorkItem.id == item_id, index) for index, item_id in enumerate(ids) if item_id in owned]
        if not positions:
            return []
        stmt = (
            update(LLCWorkItem)
            .where(LLCWorkItem.id.in_(owned))
            .values(backlog_position=case(*positions, else_=LLCWorkItem.backlog_position))
            .returning(LLCWorkItem.id)
            .execution_options(synchronize_session=False)
        )
        # A row deleted since the ownership SELECT is not returned, so it is not counted.
        written = {row[0] for row in (await session.execute(stmt)).all()}
        return [item_id for item_id in ids if item_id in written]

    async def bulk_reorder(
        self,
        session: AsyncSession,
        company_id: str,
        ordered_ids: List[str],
        *,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> Dict[str, int]:
        """Assign ``backlog_position`` 0..n-1 to items in the given order.

        Validates that every id in *ordered_ids* belongs to *company_id*.
        Returns ``{"updated": n, "unknown_count": k}`` where ``unknown_count``
        is the number of ids that were not found / did not belong to this
        company (those are ignored, not treated as errors, so partial lists
        are supported by the callers that hold subset drag-and-drop state).

        All positions are written by one UPDATE, in the caller's transaction.
        """
        if not ordered_ids:
            return {"updated": 0, "unknown_count": 0}

        deduped_ids = _dedupe_ids(ordered_ids)

        # Fetch all matching items for this company in one query to validate.
        ownership_q = select(LLCWorkItem.id).where(
            LLCWorkItem.id.in_(deduped_ids),
            LLCWorkItem.company_id == uuid.UUID(company_id),
        )
        owned_ids = {row[0] for row in (await session.execute(ownership_q)).all()}
        unknown_count = len(deduped_ids) - len(owned_ids)
        if unknown_count:
            logger.warning(
                "bulk_reorder: %d/%d ids unknown or cross-tenant for company %s",
                unknown_count,
                len(deduped_ids),
                company_id,
            )

        # Assign positions 0..n-1 only to owned items, preserving caller-supplied
        # order.  Cross-tenant / unknown ids are counted but not written.
        written_ids = await self._write_positions(session, deduped_ids, owned_ids)

        updated = len(written_ids)
        if updated:
            await session.flush()
            actor = (actor_user_id, actor_agent_id)
            await self._audit_reordered(session, company_id, written_ids, unknown_count, actor)

        logger.info(
            "bulk_reorder: %d items repositioned for company %s",
            updated,
            company_id,
        )
        return {"updated": updated, "unknown_count": unknown_count}
