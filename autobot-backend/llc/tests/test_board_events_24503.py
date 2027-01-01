# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every write that changes a card publishes a board event, after its commit and with ids only (#24503).

The services, the session hook and the database are real; only the two ways out of the process are faked.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.models.board import LLCBoard, LLCBoardColumn
from llc.models.enums import BoardType, MembershipRole, WorkItemPriority, WorkItemStatus, WorkItemType
from llc.models.heartbeat_run import LLCHeartbeatRun
from llc.models.membership import LLCCompanyMembership
from llc.models.work_item import LLCWorkItem
from llc.services import after_commit, board_events
from llc.services.activity_log import LLCActivityLogService
from llc.services.board import _DEFAULT_COLUMNS, BoardService
from llc.services.handoff import HandoffService
from llc.services.run_checkouts import ReleaseWhy, release_checkouts_for_run
from llc.services.work_item_queue import checkout_next
from llc.services.work_item_service import WorkItemService
from llc.tests import _e2e_harness as harness

pytestmark = pytest.mark.asyncio

_ANNOUNCE = board_events._announce  # kept before ``llc/conftest.py`` stubs it
_COMPANY = uuid.uuid4()
_PROJECT = uuid.uuid4()
_BOARD = uuid.uuid4()
_ITEM = uuid.uuid4()
_NODE = uuid.uuid4()
_PERSON = uuid.uuid4()
_NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
_EVENT_KEYS = {"event_type", "board_id", "work_item_id", "column_id", "new_status", "actor_id"}


async def _create_board_tables(engine) -> None:  # noqa: ANN001
    tables = [LLCBoard.__table__, LLCBoardColumn.__table__]
    for table in tables:
        harness._scrub_pg_server_defaults(table)
        harness._rebind_enums_by_value(table)
        harness._clientside_timestamps(table)
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: harness.Base.metadata.create_all(sync_conn, tables=tables))


@pytest_asyncio.fixture
async def factory():  # noqa: ANN201
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    await harness.create_loop_schema(engine)
    await _create_board_tables(engine)
    make = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )
    async with make() as session:
        session.add(LLCBoard(id=_BOARD, company_id=_COMPANY, project_id=_PROJECT, type=BoardType.KANBAN, name="B"))
        for column in _DEFAULT_COLUMNS:  # what a real board has: no Blocked and no Cancelled column
            session.add(LLCBoardColumn(board_id=_BOARD, **column))
        session.add(LLCCompanyMembership(company_id=_COMPANY, user_id=_PERSON, role=MembershipRole.MEMBER))
        await session.commit()
    yield make
    await engine.dispose()


@pytest_asyncio.fixture
async def sent(factory, monkeypatch):  # noqa: ANN001, ANN201
    """The board events published, each with its channel."""
    monkeypatch.setattr(board_events, "_announce", _ANNOUNCE)
    live = AsyncMock()
    redis = MagicMock(publish=AsyncMock())
    with (
        patch("user_management.database.get_async_session_factory", return_value=factory),
        patch("live_event_manager.publish_live_event", live),
        patch("llc.services.board.get_async_redis_client", new=AsyncMock(return_value=redis)),
        patch("llc.services.work_item_service.get_async_redis_client", new=AsyncMock(return_value=None)),
        patch("llc.services.work_item_own_task.get_async_redis_client", new=AsyncMock(return_value=None)),
        patch("llc.services.commit_publish.get_async_redis_client", new=AsyncMock(return_value=None)),
        patch("llc.services.handoff.get_async_redis_client", new=AsyncMock(return_value=MagicMock())),
        patch("llc.services.handoff.release_agent_fence", new=AsyncMock()),
        patch("llc.services.handoff.delete_if_holder", new=AsyncMock(return_value=True)),
        patch("llc.services.handoff.wake_for_item_changes", new=AsyncMock()),
        patch("llc.services.work_item_service.release_workspace_for_task", new=AsyncMock()),
        patch.object(WorkItemService, "_trigger_artifact_ingest", new=AsyncMock()),
        patch.object(LLCActivityLogService, "_publish_after_commit", new=AsyncMock()),
        patch("llc.services.work_item_service.wake_for_item_changes", new=AsyncMock()),
        patch.object(HandoffService, "_record_a2h_activity", new=AsyncMock()),
        patch.object(HandoffService, "_record_h2a_activity", new=AsyncMock()),
        patch.object(HandoffService, "_ingest_kb", new=AsyncMock(return_value=[])),
        patch.object(HandoffService, "_generate_and_update_brief_async", new=AsyncMock()),
        patch.object(HandoffService, "_generate_and_update_h2a_brief_async", new=AsyncMock()),
        patch.object(HandoffService, "_generate_brief", new=MagicMock(return_value={"title": "t"})),
    ):
        yield live


async def _drain() -> None:
    while after_commit.after_commit_tasks:
        await asyncio.gather(*after_commit.after_commit_tasks)


async def _seed(factory, **changed) -> None:  # noqa: ANN001, ANN003
    fields = {
        "id": _ITEM, "company_id": _COMPANY, "project_id": _PROJECT, "type": WorkItemType.TASK,
        "identifier": "T-24503", "title": "a secret title", "status": WorkItemStatus.READY,
        "priority": WorkItemPriority.MEDIUM, "labels": [], "linked_pr_urls": [], "requires_approval_before": [],
        "backlog_position": 0, "needs_triage": False,
    }  # fmt: skip
    async with factory() as session:
        session.add(LLCWorkItem(**{**fields, **changed}))
        await session.commit()


_HELD_BY_AGENT = {
    "status": WorkItemStatus.IN_PROGRESS, "assignee_agent_id": _NODE, "assignee_type": "agent",
    "checkout_run_id": "run-1", "checkout_locked_at": _NOW,
}  # fmt: skip
_HELD_BY_PERSON = {"status": WorkItemStatus.IN_PROGRESS, "assignee_user_id": _PERSON, "assignee_type": "user"}
_IN_REVIEW = {**_HELD_BY_PERSON, "status": WorkItemStatus.IN_REVIEW, "reviewer_user_id": _PERSON}


async def _assign(session) -> None:  # noqa: ANN001
    await WorkItemService().update(session, str(_ITEM), company_id=str(_COMPANY), assignee_user_id=str(_PERSON))


async def _checkout(session) -> None:  # noqa: ANN001
    await WorkItemService().checkout(session, str(_ITEM), str(_NODE), company_id=str(_COMPANY))


async def _take_next(session) -> None:  # noqa: ANN001
    await checkout_next(session, WorkItemService(), agent_id=str(_NODE), company_id=str(_COMPANY), run_id="run-2")


async def _release(session) -> None:  # noqa: ANN001
    await WorkItemService().release(session, str(_ITEM), str(_NODE), company_id=str(_COMPANY))


async def _claim(session) -> None:  # noqa: ANN001
    await WorkItemService().claim_human(session, str(_ITEM), str(_PERSON), str(_COMPANY))


async def _unclaim(session) -> None:  # noqa: ANN001
    await WorkItemService().unclaim_human(session, str(_ITEM), str(_PERSON), str(_COMPANY))


async def _status_update(session) -> None:  # noqa: ANN001
    """What the agent status route and the transition route call."""
    await WorkItemService().transition_status(session, str(_ITEM), WorkItemStatus.BLOCKED, company_id=str(_COMPANY))


async def _link_pr(session) -> None:  # noqa: ANN001
    """What the link route and the GitHub webhook do: assign a new list to the row."""
    item = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.id == _ITEM))).scalar_one()
    item.linked_pr_urls = ["pr-1"]


async def _to_agent(session) -> None:  # noqa: ANN001
    await HandoffService().human_to_agent(
        session,
        work_item_id=str(_ITEM),
        target_agent_id=str(_NODE),
        user_id=str(_PERSON),
        company_id=str(_COMPANY),
        human_notes="go on",
    )


async def _to_human(session) -> None:  # noqa: ANN001
    await HandoffService().agent_to_human(session, str(_ITEM), str(_NODE), str(_PERSON), str(_COMPANY))


async def _approve(session) -> None:  # noqa: ANN001
    await HandoffService().approve(session, str(_ITEM), str(_PERSON), str(_COMPANY))


async def _request_changes(session) -> None:  # noqa: ANN001
    await HandoffService().request_changes(
        session, str(_ITEM), str(_PERSON), str(_COMPANY), "again", return_to_agent_id=str(_NODE)
    )


async def _run_ended(session) -> None:  # noqa: ANN001
    why = ReleaseWhy(reason="run ended", source="test", log=MagicMock(record=AsyncMock()))
    await release_checkouts_for_run(session, LLCHeartbeatRun(id="run-1", company_id=_COMPANY, agent_id="a"), why)


_WRITES = {
    "assign": (_assign, {}),
    "checkout": (_checkout, {}),
    "take-next": (_take_next, {}),
    "release": (_release, _HELD_BY_AGENT),
    "claim": (_claim, {}),
    "unclaim": (_unclaim, _HELD_BY_PERSON),
    "status-update": (_status_update, _HELD_BY_AGENT),
    "link-pr": (_link_pr, {}),
    "handoff-to-agent": (_to_agent, _HELD_BY_PERSON),
    "handoff-to-human": (_to_human, _HELD_BY_AGENT),
    "approve": (_approve, _IN_REVIEW),
    "request-changes": (_request_changes, _IN_REVIEW),
    "run-ended": (_run_ended, _HELD_BY_AGENT),
}


@pytest.mark.parametrize("name", list(_WRITES))
async def test_the_write_publishes_one_event_after_its_commit(factory, sent, name) -> None:  # noqa: ANN001
    write, seeded = _WRITES[name]
    await _seed(factory, **seeded)

    async with factory() as session:
        await write(session)
        await _drain()
        sent.assert_not_awaited()  # nothing before the commit
        await session.commit()
    await _drain()

    sent.assert_awaited_once()
    channel, event_type, data = sent.await_args.args
    assert (channel, event_type) == (f"board:{_BOARD}", "llc:board_updated")
    assert data["work_item_id"] == str(_ITEM)
    assert set(data) == _EVENT_KEYS and "secret" not in json.dumps(data)


async def test_a_rolled_back_write_publishes_nothing(factory, sent) -> None:  # noqa: ANN001
    await _seed(factory)
    async with factory() as session:
        await _assign(session)
        await session.rollback()
    await _drain()

    sent.assert_not_awaited()


async def test_a_change_no_card_shows_publishes_nothing(factory, sent) -> None:  # noqa: ANN001
    await _seed(factory)
    async with factory() as session:
        await WorkItemService().update(session, str(_ITEM), company_id=str(_COMPANY), description="new")
        await session.commit()
    await _drain()

    sent.assert_not_awaited()


async def test_a_failed_publish_neither_fails_nor_undoes_the_write(factory, sent) -> None:  # noqa: ANN001
    await _seed(factory)
    sent.side_effect = RuntimeError("socket down")
    with patch.object(BoardService, "announce_item", new=AsyncMock(side_effect=RuntimeError("board read failed"))):
        async with factory() as session:
            await _claim(session)
            await session.commit()
        await _drain()

    async with factory() as session:
        row = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.id == _ITEM))).scalar_one()
    assert row.assignee_user_id == _PERSON


async def test_the_commit_does_not_wait_for_the_publish(factory, sent) -> None:  # noqa: ANN001
    await _seed(factory)
    release = asyncio.Event()

    async def _slow(*_args) -> None:  # noqa: ANN002
        await release.wait()

    sent.side_effect = _slow
    async with factory() as session:
        await _assign(session)
        await asyncio.wait_for(session.commit(), timeout=5)
    release.set()
    await _drain()

    sent.assert_awaited_once()


async def test_a_board_move_publishes_only_after_the_commit(factory, sent) -> None:  # noqa: ANN001
    await _seed(factory)
    async with factory() as session:
        column = (
            await session.execute(select(LLCBoardColumn).where(LLCBoardColumn.name == "In Progress"))
        ).scalar_one()
        await BoardService().move_item(session, str(_BOARD), str(_ITEM), str(column.id))
        await _drain()
        sent.assert_not_awaited()
        await session.commit()
    await _drain()

    assert {call.args[2]["column_id"] for call in sent.await_args_list} == {str(column.id)}


async def _move_to(factory, status: WorkItemStatus) -> None:  # noqa: ANN001
    async with factory() as session:
        await WorkItemService().transition_status(session, str(_ITEM), status, company_id=str(_COMPANY))
        await session.commit()
    await _drain()


def _columns(sent) -> list:  # noqa: ANN001
    """``(board channel, column id)`` of every event, in order."""
    return [(call.args[0], call.args[2]["column_id"]) for call in sent.await_args_list]


async def _column_id(factory, status: WorkItemStatus, board: uuid.UUID = _BOARD) -> str:  # noqa: ANN001
    async with factory() as session:
        columns = (await session.execute(select(LLCBoardColumn).where(LLCBoardColumn.board_id == board))).scalars()
        return next(str(c.id) for c in columns if status.value in c.status_filter)


@pytest.mark.parametrize("status", [WorkItemStatus.BLOCKED, WorkItemStatus.CANCELLED])
async def test_a_status_without_a_column_is_announced_with_no_column(factory, sent, status) -> None:  # noqa: ANN001
    await _seed(factory)

    await _move_to(factory, status)

    assert _columns(sent) == [(f"board:{_BOARD}", None)]
    assert sent.await_args.args[2]["new_status"] == status.value


async def test_a_card_that_comes_back_is_announced_in_its_column(factory, sent) -> None:  # noqa: ANN001
    await _seed(factory, status=WorkItemStatus.BLOCKED)

    await _move_to(factory, WorkItemStatus.IN_PROGRESS)

    assert _columns(sent) == [(f"board:{_BOARD}", await _column_id(factory, WorkItemStatus.IN_PROGRESS))]


async def test_a_sprint_change_tells_the_old_and_the_new_board(factory, sent) -> None:  # noqa: ANN001
    old, new, old_board, new_board = (uuid.uuid4() for _ in range(4))
    async with factory() as session:
        for board, sprint in ((old_board, old), (new_board, new)):
            session.add(LLCBoard(id=board, company_id=_COMPANY, sprint_id=sprint, type=BoardType.SPRINT, name="S"))
            session.add(LLCBoardColumn(board_id=board, **_DEFAULT_COLUMNS[1]))
        await session.commit()
    await _seed(factory, project_id=None, sprint_id=old)

    async with factory() as session:
        item = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.id == _ITEM))).scalar_one()
        item.sprint_id = new  # as ``WorkItemService.update`` assigns it
        await session.commit()
    await _drain()

    ready = await _column_id(factory, WorkItemStatus.READY, new_board)
    assert sorted(_columns(sent), key=str) == sorted(
        [(f"board:{old_board}", None), (f"board:{new_board}", ready)], key=str
    )


async def test_several_flushes_in_one_transaction_announce_once(factory, sent, monkeypatch) -> None:  # noqa: ANN001
    await _seed(factory)
    await _seed(factory, id=(other := uuid.uuid4()), identifier="T-24503-b")
    announce = AsyncMock()
    monkeypatch.setattr(board_events, "_announce", announce)

    async with factory() as session:
        for item_id in (_ITEM, other):
            item = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.id == item_id))).scalar_one()
            item.title = "renamed"
            await session.flush()
        await session.commit()
    await _drain()

    announce.assert_awaited_once()
    assert set(announce.await_args.args[0]) == {_ITEM, other}


async def test_a_rolled_back_savepoint_drops_only_what_it_wrote(factory, sent, monkeypatch) -> None:  # noqa: ANN001
    await _seed(factory)
    await _seed(factory, id=(other := uuid.uuid4()), identifier="T-24503-b")
    announce = AsyncMock()
    monkeypatch.setattr(board_events, "_announce", announce)

    async with factory() as session:
        kept = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.id == _ITEM))).scalar_one()
        kept.title = "kept"
        await session.flush()
        savepoint = await session.begin_nested()
        dropped = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.id == other))).scalar_one()
        dropped.title = "dropped"
        await session.flush()
        await savepoint.rollback()
        await session.commit()
    await _drain()

    announce.assert_awaited_once()
    assert set(announce.await_args.args[0]) == {_ITEM}
