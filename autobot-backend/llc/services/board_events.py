# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tell the open boards when a write changed what a card shows (#24503).

The one place: every ORM write of a work item passes the session's flush, so no route or service publishes
for itself. The announcement runs after the commit, as its own task with its own session: a rollback sends
nothing, and a failure or a slow Redis neither fails nor delays the write. The event carries ids only.

A bulk ``update()`` statement does not pass here. None of today's changes what a card shows: they move items
onto or off a board (sprint assign and rollover, project moves) or reorder the backlog.

``llc.services`` installs the listener, so this module imports nothing heavy at load time (#13057).
"""

from typing import Any, List

from sqlalchemy import event, inspect, select
from sqlalchemy.ext.asyncio import async_session
from sqlalchemy.orm import Session

from autobot_shared.after_commit import defer_until_commit
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_INSTALLED = "_llc_board_events_listening"

#: What ``_work_item_summary`` shows of an item. ``identifier`` never changes.
_CARD_FIELDS = (
    "title",
    "type",
    "status",
    "priority",
    "story_points",
    "assignee_type",
    "assignee_agent_id",
    "assignee_user_id",
    "linked_pr_urls",
)


def _changed_cards(session: Session) -> List[Any]:
    """Ids of the flushed work items whose card changed and that some board can show."""
    changed = []
    for row in session.dirty:
        if getattr(row, "__tablename__", None) != "llc_work_items":
            continue
        if row.project_id is None and row.sprint_id is None:  # no board shows it
            continue
        attrs = inspect(row).attrs
        if any(attrs[name].history.has_changes() for name in _CARD_FIELDS):
            changed.append(row.id)
    return changed


async def _announce(item_ids: List[Any]) -> None:
    """One board event per item and board, read from what was committed."""
    from user_management.database import get_async_session_factory

    from ..models.work_item import LLCWorkItem
    from .board import BoardService

    columns = (LLCWorkItem.id, LLCWorkItem.company_id, LLCWorkItem.project_id, LLCWorkItem.sprint_id)
    stmt = select(*columns, LLCWorkItem.status).where(LLCWorkItem.id.in_(item_ids))
    async with get_async_session_factory()() as session:
        for item in (await session.execute(stmt)).all():
            await BoardService().announce_item(session, item, None)


def _queue_announcements(session: Session, _flush_context: Any) -> None:
    """``after_flush``: queue the announcement for when this transaction commits. Never fails the write."""
    try:
        item_ids = _changed_cards(session)
        writer = async_session(session) if item_ids else None
        if writer is not None:
            defer_until_commit(writer, lambda: _announce(item_ids), "announce changed work item cards")
    except Exception:
        logger.warning("Could not queue a board announcement; the write is unaffected", exc_info=True)


def listen_for_card_changes() -> None:
    """Listen to every session, once per process.

    The mark sits on ``Session`` because a second import of this module must not add a second listener.
    """
    if not getattr(Session, _INSTALLED, False):
        event.listen(Session, "after_flush", _queue_announcements)
        setattr(Session, _INSTALLED, True)
