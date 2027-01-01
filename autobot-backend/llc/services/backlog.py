# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""LLC BacklogService — priority-ordered backlog queries and bulk sprint assignment (GH#8222).

Priority ordering is CRITICAL > HIGH > MEDIUM > LOW, implemented via a SQL CASE
expression so the DB handles sorting rather than Python.  Bulk sprint assignment
is done in a single UPDATE … WHERE id = ANY(:ids) to avoid N round-trips.

Bulk reorder (GH#9861): puts a caller-supplied, possibly partial, list of work
items in the asked order without moving any other item (#24518); see
:meth:`BacklogService.bulk_reorder`.
"""

import logging
import uuid
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import case, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.ssot_constants import QueryDefaults

from ..models.enums import ActivityEventType, WorkItemStatus, WorkItemType
from ..models.work_item import LLCWorkItem
from .actor import audit, resolve_actor
from .base import LLCServiceBase
from .work_item_queue import backlog_order
from .work_item_references import require_company_sprint

logger = logging.getLogger(__name__)

#: Namespace of the per-company advisory lock that serialises reorders (#24518).
_REORDER_LOCK_NAMESPACE = "llc-backlog-reorder"
#: Rows per position UPDATE; each row takes up to four bind parameters, far below the driver's limit.
_POSITION_BATCH = 1000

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


async def _lock_company_order(session: AsyncSession, company_id: uuid.UUID) -> None:
    """Hold the company's reorder lock until this transaction ends, so two reorders run one after the other.

    A reorder reads the whole order and writes it back; under Read Committed two of them would each read the
    old order and interleave their writes. PostgreSQL takes an advisory lock, which blocks nothing but other
    reorders of this company. SQLite (the test store) has none: its writers are serialised by the database.
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"{_REORDER_LOCK_NAMESPACE}:{company_id}"},
    )


async def _company_order(session: AsyncSession, company_id: uuid.UUID) -> Dict[uuid.UUID, int]:
    """``{id: backlog_position}`` of every work item of the company, in the list's own order."""
    query = (
        select(LLCWorkItem.id, LLCWorkItem.backlog_position)
        .where(LLCWorkItem.company_id == company_id)
        .order_by(*backlog_order())
    )
    return {row.id: row.backlog_position for row in (await session.execute(query)).all()}


def _changed_positions(current: Dict[uuid.UUID, int], sent_ids: List[uuid.UUID]) -> List[Tuple[uuid.UUID, int]]:
    """Refill the slots *sent_ids* hold in *current* in the asked order; return the rows whose number changes."""
    sent = set(sent_ids)
    asked = iter(sent_ids)
    order = [next(asked) if item_id in sent else item_id for item_id in current]
    return [(item_id, position) for position, item_id in enumerate(order) if current[item_id] != position]


def _position_stmt(batch: List[Tuple[uuid.UUID, int]], company_id: uuid.UUID, sent: set):
    """One UPDATE for *batch*. ``updated_at`` moves only for sent items: renumbering another is not an edit of it."""
    ids = [item_id for item_id, _ in batch]
    edited = [item_id for item_id in ids if item_id in sent]
    return (
        update(LLCWorkItem)
        .where(LLCWorkItem.id.in_(ids), LLCWorkItem.company_id == company_id)
        .values(
            backlog_position=case(*[(LLCWorkItem.id == item_id, position) for item_id, position in batch]),
            updated_at=case((LLCWorkItem.id.in_(edited), func.now()), else_=LLCWorkItem.updated_at),
        )
        .returning(LLCWorkItem.id)
        .execution_options(synchronize_session=False)
    )


async def _write_positions(
    session: AsyncSession, company_id: uuid.UUID, changes: List[Tuple[uuid.UUID, int]], sent_ids: List[uuid.UUID]
) -> set:
    """Write *changes* in batches; return the ids that matched no row (deleted since the order was read)."""
    sent = set(sent_ids)
    gone: set = set()
    for start in range(0, len(changes), _POSITION_BATCH):
        batch = changes[start : start + _POSITION_BATCH]
        rows = (await session.execute(_position_stmt(batch, company_id, sent))).all()
        gone |= {item_id for item_id, _ in batch} - {row[0] for row in rows}
    return gone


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
        placed_ids: List[uuid.UUID],
        unknown_count: int,
        actor: tuple[Optional[str], Optional[str]],
    ) -> None:
        """Backlog-reorder summary row: the sent items, in the order they were put."""
        after = {"ordered_ids": [str(i) for i in placed_ids], "unknown_count": unknown_count}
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

        # Order by explicit backlog_position, then priority rank, creation date
        # and id. This makes bulk_reorder's writes observable in list responses (H3).
        #
        # #15963: the `nulls_last` in `backlog_order()` is DEAD, and the sentence
        # that used to be here claimed the opposite. The column is
        # `nullable=False` with `server_default="0"` and `bulk_reorder` numbers
        # the company `0..N-1`, so no row is ever NULL: items added since sit at 0
        # and sort AHEAD of anything at position >= 1. #15964 corrected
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

    async def bulk_reorder(
        self,
        session: AsyncSession,
        company_id: str,
        ordered_ids: List[str],
        *,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> Dict[str, int]:
        """Put the sent items in the asked order without moving any other item.

        The company's full order is every one of its work items (any project, sprint or status), sorted as
        the list sorts them (:func:`backlog_order`, which also decides between equal positions). The sent
        items are redistributed over the slots they already hold in that order; every other item keeps its
        slot, so the same items stay before and after it. The result is numbered 0..N-1, so no two items
        of the company share a position, and only the rows whose number changes are written.

        Returns ``{"updated": n, "unknown_count": k}``: ``n`` sent items were placed (whether or not their
        number had to change), ``k`` ids are not work items of this company and are ignored, so a caller
        holding a partial list may send it. A repeated id counts once, at its first place.
        """
        if not ordered_ids:
            return {"updated": 0, "unknown_count": 0}

        deduped_ids = _dedupe_ids(ordered_ids)
        company_uuid = uuid.UUID(company_id)
        await _lock_company_order(session, company_uuid)
        current = await _company_order(session, company_uuid)
        sent_ids = [item_id for item_id in deduped_ids if item_id in current]
        unknown_count = len(deduped_ids) - len(sent_ids)
        if unknown_count:
            logger.warning(
                "bulk_reorder: %d/%d ids unknown or cross-tenant for company %s",
                unknown_count,
                len(deduped_ids),
                company_id,
            )

        placed_ids: List[uuid.UUID] = []
        if sent_ids:
            changes = _changed_positions(current, sent_ids)
            gone = await _write_positions(session, company_uuid, changes, sent_ids)
            placed_ids = [item_id for item_id in sent_ids if item_id not in gone]
        if placed_ids:
            await session.flush()
            actor = (actor_user_id, actor_agent_id)
            await self._audit_reordered(session, company_id, placed_ids, unknown_count, actor)

        logger.info("bulk_reorder: %d items placed for company %s", len(placed_ids), company_id)
        return {"updated": len(placed_ids), "unknown_count": unknown_count}
