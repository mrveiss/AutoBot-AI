# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC GoalService — CRUD, ancestry traversal, KB indexing (GH#8212)."""

import asyncio
import uuid
from typing import Any, Callable, Coroutine, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, lazyload

from autobot_shared.after_commit import defer_until_commit
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger

from ..company_scope import belongs_to_company
from ..models.goal import GoalLevel, GoalStatus, LLCGoal
from ..models.work_item import LLCWorkItem
from .actor import resolve_actor
from .base import LLCServiceBase
from .delete_guard import lock_row, refuse_not_empty
from .goal_lineage_cache import forget_lineages_after_commit, lineages
from .tree_walk import walk_down, walk_up

logger = get_logger(__name__)

_GOAL_LEVEL_ORDER = [
    GoalLevel.VISION,
    GoalLevel.MISSION,
    GoalLevel.OBJECTIVE,
    GoalLevel.KEY_RESULT,
]

_GOAL_COLLECTION_SUFFIX = "llc_goals"


def _goal_collection_name(company_id: str) -> str:
    return f"{company_id}_{_GOAL_COLLECTION_SUFFIX}"


def _as_goal_level(value: Any) -> GoalLevel:
    """Coerce a string or GoalLevel to GoalLevel enum."""
    if isinstance(value, GoalLevel):
        return value
    return GoalLevel(value)


def _validate_level_order(child_level: GoalLevel, parent_level: GoalLevel) -> None:
    """Raise 422 if child_level is not exactly one step below parent_level."""
    parent_idx = _GOAL_LEVEL_ORDER.index(parent_level)
    expected_idx = parent_idx + 1
    if expected_idx >= len(_GOAL_LEVEL_ORDER):
        raise HTTPException(
            status_code=422,
            detail=f"A '{parent_level.value}' goal cannot have children (it is the deepest level)",
        )
    expected = _GOAL_LEVEL_ORDER[expected_idx]
    if child_level != expected:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Invalid level hierarchy: a child of '{parent_level.value}' must be "
                f"'{expected.value}', not '{child_level.value}'"
            ),
        )


def _schedule_after_commit(
    session: AsyncSession,
    name: str,
    make_coro: Callable[[], Coroutine[Any, Any, None]],
) -> None:
    """Run *make_coro()* once *session*'s transaction has actually committed, never after a rollback.

    Rides the one after-commit queue (:func:`~autobot_shared.after_commit.defer_until_commit`, #21107): the
    work is built at fire time, so nothing bound to *session* is held across the boundary (#15612) - the row
    a post-commit hook was told about is detached the moment that session closes. The queue keeps a strong
    reference to the task (``fire_and_forget``) and logs what it raised (#15522).
    """
    if not isinstance(getattr(session, "sync_session", None), Session):
        return  # Not a real AsyncSession (e.g. test mock); skip registration
    defer_until_commit(session, lambda: _start(make_coro, name), name)


def _start(make_coro: Callable[[], Coroutine[Any, Any, None]], name: str) -> None:
    """Build the coroutine and start it as a retained task; no running loop means nothing is built."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        logger.error("No running event loop after commit - %s was not scheduled", name)
        return
    fire_and_forget(make_coro(), name=name)


def _chain_nodes(lineage: List[LLCGoal]) -> List[dict]:
    """A nearest-first lineage as root-first plain dicts."""
    return [{"id": str(g.id), "title": g.title, "level": g.level, "status": g.status} for g in reversed(lineage)]


class GoalService(LLCServiceBase):
    """CRUD + traversal + KB indexing for LLCGoal rows (GH#8212)."""

    # ------------------------------------------------------------------ CRUD

    async def create(
        self,
        session: AsyncSession,
        company_id: str,
        title: str,
        level: GoalLevel,
        *,
        description: Optional[str] = None,
        parent_goal_id: Optional[uuid.UUID] = None,
        owner_agent_id: Optional[str] = None,
        due_date: Optional[Any] = None,
        status: GoalStatus = GoalStatus.DRAFT,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> LLCGoal:
        # Fix #3: Validate level hierarchy when parent is set
        if parent_goal_id is not None:
            parent = await self.get(session, parent_goal_id)
            if parent is None:
                raise HTTPException(status_code=404, detail="Parent goal not found")
            # #13704: reject a cross-tenant parent on CREATE, as update() already
            # does. Without this, a caller could root a goal of their own company
            # under another company's goal and read that company's titles back
            # through the ancestry walk.
            if not belongs_to_company(parent, company_id):
                raise HTTPException(
                    status_code=400,
                    detail="Parent goal belongs to a different company",
                )
            _validate_level_order(level, _as_goal_level(parent.level))

        goal = LLCGoal(
            company_id=company_id,
            parent_goal_id=parent_goal_id,
            title=title,
            description=description,
            level=level.value,
            status=status.value,
            owner_agent_id=owner_agent_id,
            due_date=due_date,
        )
        session.add(goal)
        await session.flush()
        # Fix #2: Index after commit, not after flush, to avoid phantom entries on rollback
        self._schedule_post_commit_index(session, goal)
        actor = resolve_actor(actor_agent_id, actor_user_id)
        await self.activity_log.record(
            session,
            company_id=company_id,
            actor_type=actor.type,
            actor_id=actor.id,
            metadata=actor.metadata(),
            event_type="goal.created",
            entity_type="llc_goal",
            entity_id=str(goal.id),
            after={"title": title, "level": level.value, "status": status.value},
        )
        return goal

    async def get(self, session: AsyncSession, goal_id: uuid.UUID) -> Optional[LLCGoal]:
        result = await session.execute(select(LLCGoal).where(LLCGoal.id == goal_id))
        return result.scalar_one_or_none()

    async def list_by_company(
        self,
        session: AsyncSession,
        company_id: str,
        parent_goal_id: Optional[uuid.UUID] = None,
    ) -> List[LLCGoal]:
        stmt = select(LLCGoal).where(LLCGoal.company_id == company_id)
        if parent_goal_id is not None:
            stmt = stmt.where(LLCGoal.parent_goal_id == parent_goal_id)
        else:
            stmt = stmt.where(LLCGoal.parent_goal_id.is_(None))
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def list_all_by_company(self, session: AsyncSession, company_id: str) -> List[LLCGoal]:
        """Every goal for a company, at any depth (#12739).

        ``list_by_company`` forces ``parent_goal_id IS NULL`` when no parent is
        given, so it returns roots only — which is why children were unreachable
        without already knowing each parent id. Building a tree needs the whole
        set in one query rather than one round-trip per level.
        """
        result = await session.execute(select(LLCGoal).where(LLCGoal.company_id == company_id))
        return list(result.scalars().all())

    async def update(
        self,
        session: AsyncSession,
        goal_id: uuid.UUID,
        **fields: Any,
    ) -> Optional[LLCGoal]:
        goal = await self.get(session, goal_id)
        if goal is None:
            return None

        # Resolve effective parent (may be new or unchanged)
        parent: Optional[LLCGoal] = None
        if "parent_goal_id" in fields:
            new_parent_id = fields["parent_goal_id"]
            if new_parent_id is not None:
                parent = await self.get(session, new_parent_id)
                if parent is None:
                    raise HTTPException(status_code=404, detail="Parent goal not found")
                # Fix #1: Reject cross-tenant parent assignment
                if not belongs_to_company(parent, goal.company_id):
                    raise HTTPException(
                        status_code=400,
                        detail="Parent goal belongs to a different company",
                    )
        elif goal.parent_goal_id is not None:
            parent = await self.get(session, goal.parent_goal_id)

        # Fix #3: Validate level hierarchy when parent or level is changing
        if "parent_goal_id" in fields or "level" in fields:
            new_level = _as_goal_level(fields.get("level", goal.level))
            if parent is not None:
                _validate_level_order(new_level, _as_goal_level(parent.level))

        allowed = {
            "title",
            "description",
            "level",
            "status",
            "owner_agent_id",
            "due_date",
            "parent_goal_id",
        }
        for key, value in fields.items():
            if key in allowed:
                if isinstance(value, (GoalLevel, GoalStatus)):
                    setattr(goal, key, value.value)
                else:
                    setattr(goal, key, value)
        await session.flush()
        forget_lineages_after_commit(session)  # #13803: a title, status or parent may be in a cached chain
        # #12322: `updated_at` (onupdate) is populated inline by the UPDATE's
        # RETURNING clause because Base sets ``eager_defaults=True`` — so it is
        # never left expired after flush() and the router's sync
        # ``GoalResponse.model_validate`` no longer risks MissingGreenlet. The
        # previous per-call ``session.refresh(goal, ["updated_at"])`` (#12209)
        # is now redundant and removed.
        # Fix #2: Index after commit, not after flush
        self._schedule_post_commit_index(session, goal)
        return goal

    async def delete(self, session: AsyncSession, goal_id: uuid.UUID) -> bool:
        """Delete one goal that has no goals below it; 409 with their number when it has (#12695).

        ``parent_goal_id`` cascades in the database, so deleting a goal with goals below it would delete
        those too. The row is locked before they are read, so one being added cannot be missed.
        """
        await lock_row(session, LLCGoal, goal_id)
        subtree = await self.get_subtree(session, goal_id)
        if not subtree:
            return False
        refuse_not_empty("goals", len(subtree) - 1)
        company_id = subtree[0].company_id

        result = await session.execute(delete(LLCGoal).where(LLCGoal.id == goal_id))
        if result.rowcount == 0:
            return False

        forget_lineages_after_commit(session)
        # Fix #4: Remove the goal's ChromaDB entry after commit
        self._schedule_post_commit_chromadb_delete(session, company_id, [str(goal_id)])
        return True

    # ----------------------------------------------------------- Traversal

    async def _lineage(
        self, session: AsyncSession, start: "uuid.UUID | ColumnElement", company_id: str
    ) -> List[LLCGoal]:
        """The goal *start* names and the goals above it, nearest first, read in one statement (#13803).

        #13704: the walk **stops** at the first goal owned by another company rather than
        continuing through it. Scoping only the leaf is not enough — a cross-company parent
        edge makes the chain itself the leak, and such an edge was creatable until the
        guard added to :meth:`create` in the same change.
        """
        above = walk_up(LLCGoal.id, LLCGoal.parent_goal_id, start)
        is_start = (LLCGoal.id == start).label("is_start")
        stmt = select(LLCGoal, is_start).where(LLCGoal.id.in_(select(above.c.id)))
        rows = (await session.execute(stmt.options(lazyload(LLCGoal.children)))).all()
        by_id = {goal.id: goal for goal, _ in rows}
        current: Optional[LLCGoal] = next((goal for goal, first in rows if first), None)
        lineage: List[LLCGoal] = []
        visited: set = set()
        while current is not None:
            if current.id in visited:
                logger.warning("Cycle detected in goal ancestry at %s", current.id)
                break
            visited.add(current.id)
            if not belongs_to_company(current, company_id):
                logger.warning("Goal ancestry stops at %s: it belongs to another company (#13704)", current.id)
                break
            lineage.append(current)
            current = by_id.get(current.parent_goal_id)
        return lineage

    async def get_ancestors(self, session: AsyncSession, goal_id: uuid.UUID, *, company_id: str) -> List[LLCGoal]:
        """The parent chain of goal_id, root first (exclusive of goal_id), own company only (#13704)."""
        # #15930, #15989: *company_id* is the STARTING GOAL's own company, not always the caller's org: a platform
        # admin may hold a goal of another company, and passing their org stopped the walk at step one.
        lineage = await self._lineage(session, goal_id, company_id)
        return list(reversed(lineage[1:]))

    async def get_goal_ancestry_for_work_item(
        self,
        session: AsyncSession,
        goal_id: uuid.UUID,
        *,
        company_id: str,
    ) -> List[dict]:
        """Return root-first goal ancestry chain for a goal_id (GH#6469).

        Includes the goal itself as the last element.  Returns plain dicts
        (``id``, ``title``, ``level``, ``status``) so callers avoid importing
        LLCGoal.  Returns ``[]`` when the goal is not found.

        #13704: ``company_id`` scopes the lookup. This is the one method an
        untrusted goal reference reaches — the chat prompt path — so the tenant
        check lives here rather than on every internal getter, whose scope is
        already established by its own entry point. A goal belonging to another
        company yields ``[]``, indistinguishable from "no such goal".
        """
        return _chain_nodes(await self._lineage(session, goal_id, company_id))

    async def get_goal_ancestry_of_work_item(
        self, session: AsyncSession, work_item_id: str, *, company_id: str
    ) -> List[dict]:
        """:meth:`get_goal_ancestry_for_work_item` for the goal *work_item_id* names (#13803).

        The work item and its chain are one statement, cached per ``(work item, company)``. Another
        company's work item is ``[]``, as a missing one is. A failed read is not cached.
        """
        item, company = uuid.UUID(str(work_item_id)), uuid.UUID(str(company_id))
        key = (str(item), str(company))
        cached = lineages.get(key)
        if cached is None:
            own = LLCWorkItem.company_id == company
            start = select(LLCWorkItem.goal_id).where(LLCWorkItem.id == item, own).scalar_subquery()
            cached = _chain_nodes(await self._lineage(session, start, company_id))
            lineages[key] = cached
        return [dict(node) for node in cached]

    async def get_subtree(self, session: AsyncSession, goal_id: uuid.UUID) -> List[LLCGoal]:
        """Return all descendants of goal_id (BFS, inclusive of goal_id)."""
        root = await self.get(session, goal_id)
        if root is None:
            return []
        below = walk_down(LLCGoal.id, LLCGoal.parent_goal_id, goal_id)
        found = await session.execute(select(LLCGoal).where(LLCGoal.parent_goal_id.in_(select(below.c.id))))
        children: Dict[Optional[uuid.UUID], List[LLCGoal]] = {}
        for goal in found.scalars().all():
            children.setdefault(goal.parent_goal_id, []).append(goal)
        result: List[LLCGoal] = [root]
        queue: List[LLCGoal] = [root]
        visited: set = {goal_id}
        while queue:
            for child in children.get(queue.pop(0).id, []):
                if child.id not in visited:
                    visited.add(child.id)
                    result.append(child)
                    queue.append(child)
        return result

    # --------------------------------------------------------- KB indexing

    @staticmethod
    async def _load_goal_snapshot(goal_id: str, company_id: str) -> Optional[Dict[str, Any]]:
        """Read one goal's indexable fields through a session this call owns.

        The indexer runs after the request's session has committed and closed,
        so it cannot read the row that session loaded — it reloads it here,
        scoped to the owning company, and returns plain values so nothing
        session-bound escapes with the result (#15612).
        """
        from user_management.database import get_async_session_factory

        session_factory = get_async_session_factory()
        async with session_factory() as session:
            result = await session.execute(
                select(LLCGoal).where(LLCGoal.id == uuid.UUID(goal_id), LLCGoal.company_id == company_id)
            )
            goal = result.scalar_one_or_none()
            if goal is None:
                return None
            return {
                "id": str(goal.id),
                "company_id": str(goal.company_id),
                "title": goal.title,
                "description": goal.description,
                "level": goal.level,
                "status": goal.status,
                "owner_agent_id": goal.owner_agent_id,
            }

    @staticmethod
    async def _upsert_goal_document(snapshot: Dict[str, Any]) -> None:
        """Upsert one goal's document into its company-scoped collection."""
        from utils.async_chromadb_client import get_async_chromadb_client

        client = await get_async_chromadb_client()
        collection = await client.get_or_create_collection(_goal_collection_name(snapshot["company_id"]))
        text = f"{snapshot['title']}\n{snapshot['description'] or ''}".strip()
        metadata: Dict[str, Any] = {
            "company_id": snapshot["company_id"],
            "level": snapshot["level"],
            "status": snapshot["status"],
            "owner_agent_id": snapshot["owner_agent_id"] or "",
        }
        await collection.upsert(
            ids=[snapshot["id"]],
            documents=[text],
            metadatas=[metadata],
        )

    async def _index_goal(self, goal_id: str, company_id: str) -> None:
        """Index goal text into the company-scoped goal KB collection.

        Takes identifiers, not the ``LLCGoal`` row (#15612): this is scheduled
        from an ``after_commit`` hook and runs once the session that produced
        the row has been committed and closed.
        """
        try:
            snapshot = await self._load_goal_snapshot(goal_id, company_id)
            if snapshot is None:
                logger.warning("Goal %s no longer exists — nothing to index", goal_id)
                return
            await self._upsert_goal_document(snapshot)
        except Exception:
            logger.exception("Failed to index goal %s into KB — non-fatal", goal_id)

    async def _delete_from_chromadb(self, company_id: str, ids: List[str]) -> None:
        """Remove goal entries from the company-scoped KB collection."""
        try:
            from utils.async_chromadb_client import get_async_chromadb_client

            client = await get_async_chromadb_client()
            # #13920: deleting from a collection that does not exist is already
            # a no-op — creating one so the delete has somewhere to go leaves an
            # empty collection behind forever.
            collection = await client.get_collection_or_none(_goal_collection_name(company_id))
            if collection is None:
                return
            await collection.delete(ids=ids)
        except Exception:
            logger.exception("Failed to remove goals %s from KB — non-fatal", ids)

    def _schedule_post_commit_index(self, session: AsyncSession, goal: LLCGoal) -> None:
        """Register ChromaDB indexing to fire after DB commit (not after flush).

        Identifiers are read off *goal* here, while the row is still live, and
        they are all that crosses into the task — the row itself belongs to
        *session* and is detached as soon as the request ends (#15612).
        """
        goal_id = str(goal.id)
        company_id = str(goal.company_id)
        _schedule_after_commit(
            session,
            f"llc-goal-index:{goal_id}",
            lambda: self._index_goal(goal_id, company_id),
        )

    def _schedule_post_commit_chromadb_delete(self, session: AsyncSession, company_id: str, ids: List[str]) -> None:
        """Register ChromaDB bulk delete to fire after DB commit."""
        doc_ids = list(ids)
        _schedule_after_commit(
            session,
            f"llc-goal-chromadb-delete:{company_id}",
            lambda: self._delete_from_chromadb(company_id, doc_ids),
        )
