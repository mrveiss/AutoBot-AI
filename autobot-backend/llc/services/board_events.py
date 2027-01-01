# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tell the open boards when a write changed what a card shows (#24503).

The one place: every ORM write of a work item passes the session's flush, so no route or service publishes
for itself. The announcement runs after the commit, once per transaction (and once per SAVEPOINT that wrote),
as its own task with its own session: a rollback sends nothing, and a failure or a slow Redis neither fails
nor delays the write. The event carries ids only.

A bulk ``update()`` statement does not pass here, so what it moves onto or off a board is not announced:
sprint assign and rollover, and a subtree that follows its parent to another project.

``llc.services`` installs the listener, so this module imports nothing heavy at load time (#13057).
"""

from typing import Any, Dict, Tuple
from weakref import WeakKeyDictionary

from sqlalchemy import event, inspect, select
from sqlalchemy.ext.asyncio import async_session
from sqlalchemy.orm import Session

from autobot_shared.after_commit import defer_until_commit
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: Where a session keeps, per transaction, what it will announce: item id to its former (project, sprint).
_PENDING = "llc_board_events_pending"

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
#: What decides which boards show an item, in the order ``announce_item`` takes the former values.
_PLACE_FIELDS = ("project_id", "sprint_id")

Former = Tuple[Any, Any]


def _changed_cards(session: Session) -> Dict[Any, Former]:
    """The flushed work items whose card or place changed and that some board shows or showed."""
    changed = {}
    for row in session.dirty:
        if getattr(row, "__tablename__", None) != "llc_work_items":
            continue
        attrs = inspect(row).attrs
        if not any(attrs[name].history.has_changes() for name in (*_CARD_FIELDS, *_PLACE_FIELDS)):
            continue
        former = tuple(next(iter(attrs[name].history.deleted or ()), None) for name in _PLACE_FIELDS)
        if any((row.project_id, row.sprint_id, *former)):
            changed[row.id] = former
    return changed


async def _announce(changed: Dict[Any, Former]) -> None:
    """One board event per item and board, read from what was committed."""
    from user_management.database import get_async_session_factory

    from ..models.work_item import LLCWorkItem
    from .board import BoardService

    columns = (LLCWorkItem.id, LLCWorkItem.company_id, LLCWorkItem.project_id, LLCWorkItem.sprint_id)
    stmt = select(*columns, LLCWorkItem.status).where(LLCWorkItem.id.in_(list(changed)))
    async with get_async_session_factory()() as session:
        for item in (await session.execute(stmt)).all():
            await BoardService().announce_item(session, item, None, former=changed[item.id])


def _collect(session: Session, writer: Any, changed: Dict[Any, Former]) -> None:
    """Add *changed* to this transaction's batch; the first addition queues the one announcement for it.

    A SAVEPOINT has a batch of its own, so that rolling it back drops only what it wrote.
    """
    pending = session.info.setdefault(_PENDING, WeakKeyDictionary())
    transaction = session.get_nested_transaction() or session.get_transaction()
    batch = pending.get(transaction)
    if batch is None:
        batch = pending[transaction] = {}
        defer_until_commit(writer, lambda: _announce(batch), "announce changed work item cards")
    for item_id, former in changed.items():
        # The first former value wins: it names the board the item was on before this transaction.
        batch[item_id] = tuple(was or now for was, now in zip(batch.get(item_id, (None, None)), former))


def _queue_announcements(session: Session, _flush_context: Any) -> None:
    """``after_flush``: note what to announce when this transaction commits. Never fails the write."""
    try:
        changed = _changed_cards(session)
        writer = async_session(session) if changed else None
        if writer is not None:
            _collect(session, writer, changed)
    except Exception:
        logger.warning("Could not queue a board announcement; the write is unaffected", exc_info=True)


def listen_for_card_changes() -> None:
    """Listen to every session, once per process."""
    if not event.contains(Session, "after_flush", _queue_announcements):
        event.listen(Session, "after_flush", _queue_announcements)
