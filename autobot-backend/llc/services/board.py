# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC BoardService — Kanban and Sprint board management (GH#8221).

Responsibilities:
  - get_or_create_kanban  : idempotent kanban board per (company, project).
  - get_or_create_sprint_board: idempotent sprint board per (company, sprint).
  - get_board_items       : work items grouped by board column.
  - move_item             : column move → status transition + WIP-limit guard
                            + Redis publish on llc:board:{board_id}.

Real-time channel: ``llc:board:{board_id}`` — published after every successful
move.  Frontend (Phase 6) subscribes via the existing WebSocket event bus.
"""

import json
import logging
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from autobot_shared.redis_client import get_async_redis_client

from ..exceptions import WipLimitExceeded
from ..models.board import LLCBoard, LLCBoardColumn
from ..models.enums import BoardType, WorkItemStatus
from ..models.work_item import LLCWorkItem
from .base import LLCServiceBase
from .commit_publish import run_after_commit
from .company_os.errors import CompanyOsError, CompanyOsNotFound
from .work_item_gated_done import DoneGate
from .work_item_service import WorkItemService

logger = logging.getLogger(__name__)

# Default column definitions shared by both board types.
_DEFAULT_COLUMNS: List[Dict[str, Any]] = [
    {"name": "Backlog", "position": 0, "status_filter": [WorkItemStatus.BACKLOG.value], "wip_limit": None},
    {"name": "Ready", "position": 1, "status_filter": [WorkItemStatus.READY.value], "wip_limit": None},
    {"name": "In Progress", "position": 2, "status_filter": [WorkItemStatus.IN_PROGRESS.value], "wip_limit": None},
    {"name": "In Review", "position": 3, "status_filter": [WorkItemStatus.IN_REVIEW.value], "wip_limit": None},
    {"name": "Done", "position": 4, "status_filter": [WorkItemStatus.DONE.value], "wip_limit": None},
]


def _board_scope(board: LLCBoard) -> List[Any]:
    """Which work items a board shows: its project's or its sprint's.

    A board whose sprint or project was deleted shows none (#12695); without a scope it would show the whole company's.
    """
    if board.sprint_id is None and (board.type == BoardType.SPRINT or board.project_id is None):
        return [false()]
    scope: List[Any] = []
    if board.project_id is not None:
        scope.append(LLCWorkItem.project_id == board.project_id)
    if board.sprint_id is not None:
        scope.append(LLCWorkItem.sprint_id == board.sprint_id)
    return scope


class BoardService(LLCServiceBase):
    """Service for LLC board management."""

    # ------------------------------------------------------------------
    # Board creation helpers
    # ------------------------------------------------------------------

    async def get_or_create_kanban(
        self,
        session: AsyncSession,
        company_id: str,
        project_id: str,
        name: Optional[str] = None,
    ) -> LLCBoard:
        """Return the kanban board for *project_id*, creating it if absent."""
        result = await session.execute(
            select(LLCBoard).where(
                LLCBoard.company_id == uuid.UUID(company_id),
                LLCBoard.project_id == uuid.UUID(project_id),
                LLCBoard.type == BoardType.KANBAN,
            )
        )
        board = result.scalar_one_or_none()
        if board is None:
            board = await self._create_board(
                session,
                company_id=company_id,
                board_type=BoardType.KANBAN,
                name=name or "Kanban Board",
                project_id=project_id,
            )
        return board

    async def get_or_create_sprint_board(
        self,
        session: AsyncSession,
        company_id: str,
        sprint_id: str,
        name: Optional[str] = None,
    ) -> LLCBoard:
        """Return the sprint board for *sprint_id*, creating it if absent."""
        result = await session.execute(
            select(LLCBoard).where(
                LLCBoard.company_id == uuid.UUID(company_id),
                LLCBoard.sprint_id == uuid.UUID(sprint_id),
                LLCBoard.type == BoardType.SPRINT,
            )
        )
        board = result.scalar_one_or_none()
        if board is None:
            board = await self._create_board(
                session,
                company_id=company_id,
                board_type=BoardType.SPRINT,
                name=name or "Sprint Board",
                sprint_id=sprint_id,
            )
        return board

    async def _create_board(
        self,
        session: AsyncSession,
        company_id: str,
        board_type: BoardType,
        name: str,
        project_id: Optional[str] = None,
        sprint_id: Optional[str] = None,
    ) -> LLCBoard:
        board = LLCBoard(
            company_id=uuid.UUID(company_id),
            project_id=uuid.UUID(project_id) if project_id else None,
            sprint_id=uuid.UUID(sprint_id) if sprint_id else None,
            type=board_type,
            name=name,
        )
        session.add(board)
        await session.flush()  # populate board.id before FK insert

        for col_def in _DEFAULT_COLUMNS:
            session.add(
                LLCBoardColumn(
                    board_id=board.id,
                    name=col_def["name"],
                    position=col_def["position"],
                    status_filter=col_def["status_filter"],
                    wip_limit=col_def["wip_limit"],
                )
            )
        await session.flush()
        await session.refresh(board)
        return board

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def get_board(self, session: AsyncSession, board_id: str) -> Optional[LLCBoard]:
        result = await session.execute(select(LLCBoard).where(LLCBoard.id == uuid.UUID(board_id)))
        return result.scalar_one_or_none()

    async def list_boards(self, session: AsyncSession, company_id: str) -> Sequence[LLCBoard]:
        """All boards for a company, newest first (GH#10219 — board reachability)."""
        result = await session.execute(
            select(LLCBoard).where(LLCBoard.company_id == uuid.UUID(company_id)).order_by(LLCBoard.created_at.desc())
        )
        return result.scalars().all()

    # ------------------------------------------------------------------
    # Update / Delete (GH#12695 — boards were the only entity with no
    # backend PUT/DELETE, so a board created by mistake could never be
    # renamed or removed.)
    # ------------------------------------------------------------------

    async def update_board(self, session: AsyncSession, board_id: str, name: str) -> Optional[LLCBoard]:
        """Rename a board. Returns None when it does not exist.

        Only ``name`` is updatable by design: type/project_id/sprint_id
        participate in the uq_llc_boards_company_project_type and
        ..._sprint_type constraints, so changing them would silently collide
        with an existing board rather than doing what the caller meant.
        """
        board = await self.get_board(session, board_id)
        if board is None:
            return None
        board.name = name
        await session.flush()
        await session.refresh(board)
        return board

    async def delete_board(self, session: AsyncSession, board_id: str) -> bool:
        """Delete a board and its columns. Returns False when it does not exist.

        Columns go with it: LLCBoardColumn declares ondelete="CASCADE" and the
        relationship is cascade="all, delete-orphan", so no orphan rows remain.
        Work items are NOT touched — they belong to the project, not the board,
        and deleting a view must not destroy the work it displays.
        """
        board = await self.get_board(session, board_id)
        if board is None:
            return False
        await session.delete(board)
        await session.flush()
        return True

    async def get_board_items(self, session: AsyncSession, board_id: str) -> Dict[str, Any]:
        """Return board columns with work items grouped per column.

        Result shape::

            {
                "board": {id, name, type, ...},
                "columns": [
                    {
                        "id": "...",
                        "name": "In Progress",
                        "position": 2,
                        "status_filter": ["in_progress"],
                        "wip_limit": null,
                        "items": [ <LLCWorkItem>, ... ],
                    },
                    ...
                ],
            }
        """
        board = await self.get_board(session, board_id)
        if board is None:
            raise CompanyOsNotFound(f"Board {board_id} not found")

        # Collect all statuses covered by this board's columns so we can
        # fetch matching work items in one query.
        all_statuses: List[str] = []
        for col in board.columns:
            all_statuses.extend(col.status_filter)

        scope_filter = _board_scope(board)

        items_result = await session.execute(
            select(LLCWorkItem).where(
                LLCWorkItem.company_id == board.company_id,
                LLCWorkItem.status.in_(all_statuses),
                *scope_filter,
            )
        )
        items: Sequence[LLCWorkItem] = items_result.scalars().all()

        # Group items by column (each item lands in the first column whose
        # status_filter contains the item's current status).
        status_to_column: Dict[str, str] = {}
        for col in board.columns:
            for s in col.status_filter:
                status_to_column[s] = str(col.id)

        column_items: Dict[str, List[LLCWorkItem]] = {str(col.id): [] for col in board.columns}
        for item in items:
            # WorkItemStatus is a (str, Enum), so str(enum) yields the member NAME
            # ('WorkItemStatus.READY'), not the value ('ready'). Use .value when
            # present so enum- and plain-string statuses both map correctly.
            status_key = item.status.value if hasattr(item.status, "value") else item.status
            col_id = status_to_column.get(status_key)
            if col_id and col_id in column_items:
                column_items[col_id].append(item)

        return {
            "board": board,
            "columns": [
                {
                    "id": str(col.id),
                    "name": col.name,
                    "position": col.position,
                    "status_filter": col.status_filter,
                    "wip_limit": col.wip_limit,
                    "items": column_items[str(col.id)],
                }
                for col in board.columns
            ],
        }

    # ------------------------------------------------------------------
    # Move
    # ------------------------------------------------------------------

    @staticmethod
    async def _enforce_wip_limit(session: AsyncSession, board: LLCBoard, column: LLCBoardColumn) -> None:
        """Raise WipLimitExceeded when *column* is at its limit."""
        if column.wip_limit is None:
            return
        scope_filter = _board_scope(board)

        count_result = await session.execute(
            select(func.count(LLCWorkItem.id)).where(
                LLCWorkItem.company_id == board.company_id,
                LLCWorkItem.status.in_(column.status_filter),
                *scope_filter,
            )
        )
        current_count = count_result.scalar_one()
        if current_count >= column.wip_limit:
            raise WipLimitExceeded(column.name, column.wip_limit, current_count)

    async def move_item(
        self,
        session: AsyncSession,
        board_id: str,
        work_item_id: str,
        column_id: str,
        actor_id: Optional[str] = None,
        acting_user: Optional[uuid.UUID] = None,
        done_gate: Optional[DoneGate] = None,
    ) -> LLCWorkItem:
        """Move *work_item_id* into *column_id*, enforcing WIP limit.

        Steps:
        1. Load the board and target column.
        2. Count current items in the target column; raise WipLimitExceeded
           if at limit.
        3. Derive the new work item status from column.status_filter[0].
        4. Delegate the status transition to WorkItemService.
        5. Publish ``llc:board:{board_id}`` to Redis once the caller commits.
        """
        board = await self.get_board(session, board_id)
        if board is None:
            raise CompanyOsNotFound(f"Board {board_id} not found")

        col_result = await session.execute(
            select(LLCBoardColumn).where(
                LLCBoardColumn.id == uuid.UUID(column_id),
                LLCBoardColumn.board_id == uuid.UUID(board_id),
            )
        )
        column = col_result.scalar_one_or_none()
        if column is None:
            raise CompanyOsNotFound(f"Column {column_id} not found on board {board_id}")

        await self._enforce_wip_limit(session, board, column)
        if not column.status_filter:
            raise CompanyOsError(f"Column {column_id} has no status_filter configured")

        new_status = WorkItemStatus(column.status_filter[0])
        work_item_svc = WorkItemService(activity_log=self.activity_log)
        updated_item = await work_item_svc.transition_status(
            session,
            work_item_id,
            new_status,
            company_id=str(board.company_id),
            acting_user=acting_user,
            done_gate=done_gate,
        )

        await run_after_commit(
            session,
            lambda: self._publish_board_event(
                board_id=board_id,
                event_type="llc:board_updated",
                work_item_id=work_item_id,
                column_id=column_id,
                new_status=new_status.value,
                actor_id=actor_id,
            ),
            f"announce a move on board {board_id}",
        )
        return updated_item

    async def announce_item(
        self,
        session: AsyncSession,
        item: LLCWorkItem,
        actor_id: Optional[str],
        former: Tuple[Optional[uuid.UUID], Optional[uuid.UUID]] = (None, None),
    ) -> None:
        """Tell the boards that show *item* which column it is in now (``board_events`` calls this).

        The column is ``None`` when no column of a board holds the item's status, and on a board it has just
        left: *former* is the ``(project_id, sprint_id)`` it was moved from.
        Call it after the commit. Never raises: the write has already landed.
        """
        projects = [p for p in (item.project_id, former[0]) if p is not None]
        sprints = [sprint for sprint in (item.sprint_id, former[1]) if sprint is not None]
        if not projects and not sprints:  # no board shows an item with neither
            return
        try:
            query = select(LLCBoard).options(selectinload(LLCBoard.columns))
            query = query.where(
                LLCBoard.company_id == item.company_id,
                or_(LLCBoard.project_id.in_(projects), LLCBoard.sprint_id.in_(sprints)),
            )
            boards = (await session.execute(query)).scalars().all()
            for board in boards:
                left = (former[0] is not None and board.project_id == former[0]) or (
                    former[1] is not None and board.sprint_id == former[1]
                )
                await self._announce_on(session, board, item, actor_id, left)
        except Exception:
            logger.exception("Failed to announce work item %s on its boards", item.id)

    async def _announce_on(
        self, session: AsyncSession, board: LLCBoard, item: LLCWorkItem, actor_id: Optional[str], left: bool
    ) -> None:
        shown = await session.execute(select(LLCWorkItem.id).where(LLCWorkItem.id == item.id, *_board_scope(board)))
        here = shown.scalar_one_or_none() is not None
        if not here and not left:
            return
        column = next((c for c in board.columns if here and item.status in (c.status_filter or [])), None)
        status = WorkItemStatus(item.status).value
        column_id = None if column is None else str(column.id)
        await self._publish_board_event(str(board.id), "llc:board_updated", str(item.id), column_id, status, actor_id)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _publish_board_event(
        self,
        board_id: str,
        event_type: str,
        work_item_id: str,
        column_id: Optional[str],
        new_status: str,
        actor_id: Optional[str],
    ) -> None:
        """Publish a board update event to Redis pub/sub.

        Channel: ``llc:board:{board_id}``
        Never raises — publishing failures are logged but must not break
        the calling move_item operation.
        """
        data = {
            "event_type": event_type,
            "board_id": board_id,
            "work_item_id": work_item_id,
            "column_id": column_id,
            "new_status": new_status,
            "actor_id": actor_id,
        }
        # In-process fan-out to /ws/live subscribers (channel board:{id}) — the
        # LiveEventManager is what the WebSocket endpoint serves. Kept alongside
        # the raw-Redis publish below so cross-process consumers still receive it.
        try:
            from live_event_manager import publish_live_event

            await publish_live_event(f"board:{board_id}", event_type, data)
        except Exception:
            logger.exception("Failed to publish board:%s live event", board_id)

        redis = await get_async_redis_client()
        if redis is None:
            logger.warning("Redis unavailable — skipping llc:board:%s publish", board_id)
            return
        try:
            await redis.publish(f"llc:board:{board_id}", json.dumps(data))
        except Exception:
            logger.exception("Failed to publish llc:board:%s event", board_id)
