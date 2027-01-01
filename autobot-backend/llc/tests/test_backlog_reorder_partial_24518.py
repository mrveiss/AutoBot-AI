# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A reorder of a partly loaded backlog moves only what was asked (#24518).

Real in-memory SQLite. Two reorders at once need real locks: that test is
``tests/migrations/test_backlog_reorder_race_24518.py``.
"""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import event, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.models.enums import WorkItemPriority, WorkItemStatus, WorkItemType
from llc.models.work_item import LLCWorkItem
from llc.services import backlog as backlog_module
from llc.services.backlog import BacklogService

# Registers the SQLite compile shims before any schema is built.
from llc.tests import _e2e_harness as harness  # noqa: F401

_LONG_AGO = datetime(2020, 1, 1, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def engine():  # noqa: ANN201
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    await harness.create_loop_schema(eng)
    yield eng
    await eng.dispose()


@pytest.fixture
def maker(engine):  # noqa: ANN001, ANN201
    return async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )


@pytest.fixture
def log():
    return MagicMock(record=AsyncMock())


async def _seed(maker, company, count, **columns):  # noqa: ANN001, ANN003, ANN202
    """*count* items of *company*, oldest first; a list value in *columns* is given out item by item."""
    items = []
    for number in range(count):
        values = {key: value[number] if isinstance(value, list) else value for key, value in columns.items()}
        items.append(
            LLCWorkItem(
                id=uuid.uuid4(),
                company_id=company,
                identifier=f"WI-{uuid.uuid4().hex}",
                type=WorkItemType.TASK.value,
                title=f"Item {number}",
                status=WorkItemStatus.BACKLOG.value,
                version=1,
                labels=[],
                created_at=_LONG_AGO + timedelta(seconds=number),
                updated_at=_LONG_AGO,
                **values,
            )
        )
    async with maker() as session:
        session.add_all(items)
        await session.commit()
    return [item.id for item in items]


async def _reorder(maker, log, company, ids):  # noqa: ANN001, ANN202
    async with maker() as session:
        result = await BacklogService(activity_log=log).bulk_reorder(session, str(company), [str(i) for i in ids])
        await session.commit()
    return result


async def _rows(maker, company):  # noqa: ANN001, ANN202
    """``(id, position, updated_at)`` of the company's items in the list's order."""
    query = (
        select(LLCWorkItem.id, LLCWorkItem.backlog_position, LLCWorkItem.updated_at)
        .where(LLCWorkItem.company_id == company)
        .order_by(*backlog_module.backlog_order())
    )
    async with maker() as session:
        return (await session.execute(query)).all()


async def _assert_order(maker, company, expected):  # noqa: ANN001, ANN202
    rows = await _rows(maker, company)
    assert [row.id for row in rows] == expected
    assert [row.backlog_position for row in rows] == list(range(len(expected)))


async def test_a_second_page_keeps_the_first_and_third_where_they_are(maker, log):  # noqa: ANN001
    company = uuid.uuid4()
    a, b, c, d, e, f = await _seed(maker, company, 6)
    async with maker() as session:
        page, _ = await BacklogService(activity_log=log).list_backlog(session, str(company), limit=2, offset=2)
    assert [item.id for item in page] == [c, d]

    await _reorder(maker, log, company, [d, c])

    await _assert_order(maker, company, [a, b, d, c, e, f])


async def test_one_project_of_several_is_reordered_in_its_own_slots(maker, log):  # noqa: ANN001
    company, ours, theirs = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    a, x, b, y, c = await _seed(maker, company, 5, project_id=[ours, theirs, ours, theirs, ours])

    await _reorder(maker, log, company, [c, a, b])

    await _assert_order(maker, company, [c, x, a, y, b])


async def test_equal_positions_are_resolved_as_the_list_shows_them(maker, log):  # noqa: ANN001
    company = uuid.uuid4()
    medium, high = WorkItemPriority.MEDIUM.value, WorkItemPriority.HIGH.value
    a, b, c, d = await _seed(maker, company, 4, backlog_position=[1, 1, 0, 0], priority=[medium, high, medium, high])
    assert [row.id for row in await _rows(maker, company)] == [d, c, b, a]

    await _reorder(maker, log, company, [a, c])

    await _assert_order(maker, company, [d, a, b, c])


async def test_items_equal_in_everything_keep_one_order(maker, log):  # noqa: ANN001
    company = uuid.uuid4()
    ids = await _seed(maker, company, 4)
    async with maker() as session:
        await session.execute(update(LLCWorkItem).values(created_at=_LONG_AGO))
        await session.commit()
    before = [row.id for row in await _rows(maker, company)]
    assert before == sorted(ids, key=lambda item_id: item_id.hex)

    await _reorder(maker, log, company, [before[2], before[1]])

    await _assert_order(maker, company, [before[0], before[2], before[1], before[3]])


async def test_null_positions_sort_last_and_get_a_number(monkeypatch, log):  # noqa: ANN001
    """The column is NOT NULL today; the list orders a null last, and a reorder must agree with it."""
    monkeypatch.setattr(LLCWorkItem.__table__.c.backlog_position, "nullable", True)
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    await harness.create_loop_schema(eng)
    maker = async_sessionmaker(eng, class_=AsyncSession)  # canonical: ignore py-adhoc-db-engine (test-local)
    company = uuid.uuid4()
    a, b, c, d = await _seed(maker, company, 4, backlog_position=[0, 0, 5, 5])
    async with maker() as session:
        await session.execute(update(LLCWorkItem).where(LLCWorkItem.id.in_([a, b])).values(backlog_position=None))
        await session.commit()

    await _reorder(maker, log, company, [b, a])

    await _assert_order(maker, company, [c, d, b, a])
    await eng.dispose()


async def test_unknown_and_foreign_ids_are_counted_and_the_other_company_is_untouched(maker, log):  # noqa: ANN001
    company, other = uuid.uuid4(), uuid.uuid4()
    a, b = await _seed(maker, company, 2)
    foreign = await _seed(maker, other, 3, backlog_position=[7, 7, 9])
    before = await _rows(maker, other)

    result = await _reorder(maker, log, company, [b, foreign[2], uuid.uuid4(), a, b])

    assert result == {"updated": 2, "unknown_count": 2}
    await _assert_order(maker, company, [b, a])
    assert await _rows(maker, other) == before
    after = log.record.await_args.kwargs["after"]
    assert after == {"ordered_ids": [str(b), str(a)], "unknown_count": 2}


async def test_only_rows_whose_position_changes_are_written(maker, engine, log):  # noqa: ANN001
    company = uuid.uuid4()
    a, b, c, d, e = await _seed(maker, company, 5, backlog_position=[0, 1, 2, 3, 4])
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE written (title TEXT)"))
        await conn.execute(
            text("CREATE TRIGGER t AFTER UPDATE ON llc_work_items BEGIN INSERT INTO written VALUES (new.title); END")
        )

    await _reorder(maker, log, company, [c, b, d])

    async with maker() as session:
        written = (await session.execute(text("SELECT title FROM written ORDER BY title"))).scalars().all()
    assert written == ["Item 1", "Item 2"]
    await _assert_order(maker, company, [a, c, b, d, e])


async def test_a_renumbered_item_that_was_not_sent_does_not_look_edited(maker, log):  # noqa: ANN001
    company = uuid.uuid4()
    a, b, c, d = await _seed(maker, company, 4)

    await _reorder(maker, log, company, [c, b])

    await _assert_order(maker, company, [a, c, b, d])
    edited = {row.id: row.updated_at.replace(tzinfo=None) for row in await _rows(maker, company)}
    assert edited[a] == edited[d] == _LONG_AGO.replace(tzinfo=None)  # d was renumbered 0 -> 3
    assert edited[b] > edited[d] and edited[c] > edited[d]


async def test_thousands_of_rows_take_a_few_statements(maker, engine, log):  # noqa: ANN001
    company = uuid.uuid4()
    ids = await _seed(maker, company, 2500)
    updates = []

    def _count(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith("UPDATE"):
            updates.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _count)
    result = await _reorder(maker, log, company, ids[::-1])

    assert result == {"updated": 2500, "unknown_count": 0}
    assert len(updates) == 3
    await _assert_order(maker, company, ids[::-1])


async def test_an_item_deleted_after_the_order_was_read_is_not_counted(maker, log, monkeypatch):  # noqa: ANN001
    company = uuid.uuid4()
    a, b = await _seed(maker, company, 2)
    read = backlog_module._company_order

    async def _with_a_ghost(session, company_id):  # noqa: ANN001, ANN202
        return {**await read(session, company_id), ghost: 99}

    ghost = uuid.uuid4()
    monkeypatch.setattr(backlog_module, "_company_order", _with_a_ghost)

    result = await _reorder(maker, log, company, [ghost, a, b])

    assert result == {"updated": 2, "unknown_count": 0}
    assert log.record.await_args.kwargs["after"]["ordered_ids"] == [str(a), str(b)]


async def test_nothing_is_audited_when_no_id_is_the_companys(maker, log):  # noqa: ANN001
    result = await _reorder(maker, log, uuid.uuid4(), [uuid.uuid4()])

    assert result == {"updated": 0, "unknown_count": 1}
    log.record.assert_not_awaited()


async def test_postgres_takes_the_company_lock_before_it_reads_the_order(log):  # noqa: ANN001
    session = AsyncMock()
    session.get_bind = MagicMock(return_value=MagicMock(dialect=MagicMock()))
    session.get_bind.return_value.dialect.name = "postgresql"
    session.execute.return_value = MagicMock(all=MagicMock(return_value=[]))
    company = uuid.uuid4()

    await BacklogService(activity_log=log).bulk_reorder(session, str(company), [str(uuid.uuid4())])

    first = session.execute.await_args_list[0].args
    assert "pg_advisory_xact_lock" in str(first[0])
    assert first[1] == {"lock_key": f"llc-backlog-reorder:{company}"}
