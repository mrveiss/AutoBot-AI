# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each of these reads as many statements for 10 rows as for 1, against a real SQLite database (#18118)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api import canvas as canvas_api
from api.schemas_canvas import CanvasPutRequest
from autobot_shared.testkit.statement_count import count_statements, read_statements
from canvas.models import Canvas, CanvasCell
from llc.api import work_items
from llc.kb.inheritance import KbInheritanceResolver
from llc.models.enums import WorkItemStatus, WorkItemType
from llc.models.goal import LLCGoal
from llc.models.work_item import LLCWorkItem, LLCWorkItemRelation
from llc.services import budget, work_item_hierarchy
from llc.services.backlog import BacklogService
from llc.services.company import CompanyNotFoundError, CompanyService
from llc.services.company_move_lock import CompanyCycleError, CompanyMoveLockMixin
from llc.services.company_os.errors import CompanyOsNotFound
from llc.services.company_os.loaders import require_roles_in_company
from llc.services.goal import GoalService
from llc.services.template import _upsert_tags

# The harness registers the SQLite compile shims and adapts the LLC tables before any schema is built.
from llc.tests import _e2e_harness as harness
from models.agent_org import AgentOrgNode
from models.code_pattern import CodePattern
from models.session_share import SessionShare, SessionShareAdoption
from routers.code_completion import _store_patterns
from security import session_shares
from user_management.models.base import Base
from user_management.models.organization import Organization
from user_management.models.user import User

ROWS = (1, 10)


@pytest_asyncio.fixture
async def database(tmp_path):
    """(engine, session factory) over a fresh file database with the tables these paths read."""
    for model in (Canvas, CanvasCell):
        harness._scrub_pg_server_defaults(model.__table__)
    url = f"sqlite+aiosqlite:///{tmp_path / 'counts.db'}"
    engine = create_async_engine(url)  # canonical: ignore py-adhoc-db-engine (test-local engine)
    await harness.create_loop_schema(engine)
    tables = [m.__table__ for m in (Canvas, CanvasCell, CodePattern, SessionShare, SessionShareAdoption)]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=tables)
        await conn.execute(
            text("CREATE TABLE llc_template_tags (template_id TEXT, tag TEXT, PRIMARY KEY (template_id, tag))")
        )
    try:
        maker = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
            engine, expire_on_commit=False
        )
        yield engine, maker
    finally:
        await engine.dispose()


async def _store(maker, *rows) -> None:
    async with maker() as db:
        for row in rows:
            db.add(row)
            await db.flush()  # parents before children
        await db.commit()


async def _company_chain(maker, length: int) -> list[uuid.UUID]:
    """Ids of *length* companies, the first at the top, each the parent of the next."""
    ids = [uuid.uuid4() for _ in range(length)]
    parents = [None, *ids[:-1]]
    rows = [Organization(id=i, name=str(i), slug=str(i), parent_org_id=p) for i, p in zip(ids, parents)]
    await _store(maker, *rows)
    return ids


@pytest.mark.asyncio
async def test_canvas_autosave_reads_its_cells_at_once(database, monkeypatch) -> None:
    engine, maker = database
    monkeypatch.setattr(canvas_api, "_publish_cell", AsyncMock())
    counts = []
    for rows in ROWS:
        canvas = Canvas(id=uuid.uuid4(), user_id="u1")
        cells = [CanvasCell(id=uuid.uuid4(), canvas_id=canvas.id, user_id="u1") for _ in range(rows)]
        await _store(maker, canvas, *cells)
        body = CanvasPutRequest(cells=[{"id": c.id, "position": n + 1, "content": "x"} for n, c in enumerate(cells)])
        async with maker() as db:
            with count_statements(engine) as sent:
                await canvas_api.put_canvas(canvas.id, body, current_user={"user_id": "u1"}, session=db)
        counts.append(len(sent))
        async with maker() as db:
            stored = await db.execute(select(CanvasCell.content).where(CanvasCell.canvas_id == canvas.id))
            assert list(stored.scalars()) == ["x"] * rows
    assert counts[0] == counts[1]


def _goal(parent: LLCGoal | None, title: str) -> LLCGoal:
    parent_id = parent.id if parent else None
    return LLCGoal(id=uuid.uuid4(), company_id="co1", parent_goal_id=parent_id, title=title, level="objective")


@pytest.mark.asyncio
async def test_goal_subtree_is_read_at_once_and_stays_breadth_first(database) -> None:
    engine, maker = database
    counts = []
    for rows in ROWS:
        chain = [_goal(None, "0")]
        for n in range(1, rows + 1):
            chain.append(_goal(chain[-1], str(n)))
        sibling = _goal(chain[0], "sibling")
        await _store(maker, *chain, sibling)
        async with maker() as db:
            with count_statements(engine) as sent:
                subtree = await GoalService().get_subtree(db, chain[0].id)
        titles = [g.title for g in subtree]
        assert titles[0] == "0" and set(titles[1:3]) == {"1", "sibling"}
        assert titles[3:] == [str(n) for n in range(2, rows + 1)]
        counts.append(len(sent))
    assert counts[0] == counts[1]


@pytest.mark.asyncio
async def test_company_chain_is_read_at_once(database) -> None:
    engine, maker = database
    counts = []
    for rows in ROWS:
        ids = await _company_chain(maker, rows)
        async with maker() as db:
            mover = CompanyMoveLockMixin()
            mover.session = db
            with count_statements(engine) as sent:
                chain = await mover._chain_ids(ids[-1])
        assert chain == ids[::-1]
        counts.append(len(sent))
    assert counts == [1, 1]


@pytest.mark.asyncio
async def test_company_chain_still_refuses_a_loop(database) -> None:
    _, maker = database
    ids = await _company_chain(maker, 3)
    async with maker() as db:
        (await db.get(Organization, ids[0])).parent_org_id = ids[-1]
        await db.commit()
        mover = CompanyMoveLockMixin()
        mover.session = db
        with pytest.raises(CompanyCycleError):
            await mover._chain_ids(ids[-1])


@pytest.mark.asyncio
async def test_kb_collections_of_a_company_chain_are_read_at_once(database) -> None:
    engine, maker = database
    counts = []
    for rows in ROWS:
        ids = await _company_chain(maker, rows)
        async with maker() as db:
            with count_statements(engine) as sent:
                collections = await KbInheritanceResolver().get_query_collections(db, str(ids[-1]))
        assert len(collections) == rows
        counts.append(len(sent))
    assert counts[0] == counts[1]


def _company(name: str, parent: Organization | None = None, **columns) -> Organization:
    parent_id = parent.id if parent else None
    return Organization(id=uuid.uuid4(), name=name, slug=uuid.uuid4().hex, parent_org_id=parent_id, **columns)


def _names(node) -> list:
    return [node.name, *[_names(child) for child in node.children]]


@pytest.mark.asyncio
async def test_sub_company_tree_is_read_at_once_without_deleted_branches(database) -> None:
    engine, maker = database
    counts = []
    for rows in ROWS:
        root = _company("root")
        chain = [root]
        for n in range(rows):
            chain.append(_company(f"c{n}", chain[-1]))
        gone = _company("gone", root, deleted_at=datetime.now(timezone.utc))
        orphan = _company("orphan", gone)  # alive, but only reachable through a deleted company
        early = _company("a-first", root)
        await _store(maker, *chain, gone, orphan, early)
        async with maker() as db:
            with count_statements(engine) as sent:
                tree = await CompanyService(session=db).get_sub_company_tree(root.id)
        assert [child.name for child in tree.children] == ["a-first", "c0"]
        below = _names(tree.children[1])
        assert "gone" not in str(_names(tree)) and "orphan" not in str(_names(tree))
        assert str(below).count("'c") == rows
        counts.append(len(sent))
    assert counts[0] == counts[1]


@pytest.mark.asyncio
async def test_company_ancestry_is_read_at_once_root_first(database) -> None:
    engine, maker = database
    counts = []
    for rows in ROWS:
        ids = await _company_chain(maker, rows + 1)
        async with maker() as db:
            with count_statements(engine) as sent:
                ancestors = await CompanyService(session=db).get_ancestry(ids[-1])
        assert [company.id for company in ancestors] == ids[:-1]
        counts.append(len(sent))
    assert counts == [1, 1]


@pytest.mark.asyncio
async def test_company_ancestry_refuses_a_deleted_or_missing_company(database) -> None:
    _, maker = database
    ids = await _company_chain(maker, 3)
    async with maker() as db:
        (await db.get(Organization, ids[0])).deleted_at = datetime.now(timezone.utc)
        await db.commit()
        for asked, missing in ((ids[2], ids[0]), (ids[0], ids[0]), (uuid.UUID(int=0), uuid.UUID(int=0))):
            with pytest.raises(CompanyNotFoundError, match=str(missing)):
                await CompanyService(session=db).get_ancestry(asked)


@pytest.mark.asyncio
async def test_a_company_loop_ends_the_ancestry_and_fails_the_tree(database) -> None:
    _, maker = database
    ids = await _company_chain(maker, 3)
    async with maker() as db:
        (await db.get(Organization, ids[0])).parent_org_id = ids[-1]
        await db.commit()
        service = CompanyService(session=db)
        assert [company.id for company in await service.get_ancestry(ids[-1])] == ids[:-1]
        with pytest.raises(CompanyCycleError):
            await service.get_sub_company_tree(ids[0])


def _work_item(company_id: uuid.UUID) -> LLCWorkItem:
    item_id = uuid.uuid4()
    return LLCWorkItem(
        id=item_id,
        company_id=company_id,
        project_id=uuid.uuid4(),
        identifier=f"WI-{item_id.hex}",
        type=WorkItemType.TASK.value,
        title="item",
        status=WorkItemStatus.BACKLOG.value,
        labels=[],
    )


@pytest.mark.asyncio
async def test_backlog_reorder_writes_all_positions_at_once(database) -> None:
    engine, maker = database
    service = BacklogService(activity_log=MagicMock(record=AsyncMock()))
    counts = []
    for rows in ROWS:
        company = uuid.uuid4()
        items = [_work_item(company) for _ in range(rows)]
        await _store(maker, *items)
        order = [str(i.id) for i in reversed(items)]
        async with maker() as db:
            with count_statements(engine) as sent:
                result = await service.bulk_reorder(db, str(company), order)
            await db.commit()
        assert result == {"updated": rows, "unknown_count": 0}
        counts.append(len(sent))
        async with maker() as db:
            found = await db.execute(
                select(LLCWorkItem.id).where(LLCWorkItem.company_id == company).order_by(LLCWorkItem.backlog_position)
            )
            assert [str(i) for i in found.scalars()] == order
    assert counts[0] == counts[1]


@pytest.mark.asyncio
async def test_template_tags_are_inserted_at_once(database) -> None:
    engine, maker = database
    counts = []
    for rows in ROWS:
        async with maker() as db:
            with count_statements(engine) as sent:
                await _upsert_tags(db, uuid.uuid4(), [f"Tag{n}" for n in range(rows)])
            await db.commit()
        counts.append(len(sent))
    assert counts == [1, 1]


@pytest.mark.asyncio
async def test_adopted_shares_are_inserted_at_once(database, monkeypatch) -> None:
    engine, maker = database
    monkeypatch.setattr(session_shares, "_factory", lambda: maker)
    counts = []
    for rows in ROWS:
        users = [f"u{n}" for n in range(rows)]
        with count_statements(engine) as sent:
            await session_shares.durable_add_unless_adopted(f"chat-{rows}", users)
        counts.append(len(sent))
        assert sorted(await session_shares.durable_participants(f"chat-{rows}")) == sorted(users)
    assert counts == [1, 1]


@pytest.mark.asyncio
async def test_extracted_patterns_are_looked_up_at_once(database) -> None:
    engine, maker = database
    counts = []
    for rows in ROWS:
        found = [
            {"signature": f"def f{rows}_{n}()", "file_path": "a.py", "line_number": n, "pattern_type": "function"}
            | {"language": "python"}
            for n in range(rows)
        ]
        async with maker() as db:
            with count_statements(engine) as sent:
                added = await _store_patterns(db, found + found[:1])
            await db.commit()
        assert added == rows
        counts.append(len(read_statements(sent)))
        async with maker() as db:
            with count_statements(engine) as sent:
                assert await _store_patterns(db, found) == 0
            await db.commit()
        counts.append(len(read_statements(sent)))
    assert counts == [1, 1, 1, 1]


@pytest.mark.asyncio
async def test_the_parent_chain_of_a_work_item_is_checked_in_one_read(database) -> None:
    engine, maker = database
    counts = []
    for rows in (2, 10):
        company = uuid.uuid4()
        items = [_work_item(company) for _ in range(rows)]
        for parent, child in zip(items, items[1:]):
            child.parent_id = parent.id
        await _store(maker, *items)
        async with maker() as db:
            bottom = await db.get(LLCWorkItem, items[-1].id)
            with count_statements(engine) as sent:
                await work_item_hierarchy._assert_no_cycle(db, str(company), None, bottom)
        counts.append(len(read_statements(sent)))
    assert counts == [1, 1]


@pytest.mark.asyncio
async def test_the_roles_of_a_plan_are_read_at_once() -> None:
    company, roles = uuid.uuid4(), [uuid.uuid4() for _ in range(10)]
    found = MagicMock()
    found.scalars.return_value = roles
    db = MagicMock(execute=AsyncMock(return_value=found))

    await require_roles_in_company(db, company, roles)
    with pytest.raises(CompanyOsNotFound):
        await require_roles_in_company(db, company, [*roles, uuid.uuid4()])

    assert db.execute.await_count == 2


@pytest.mark.asyncio
async def test_a_budget_row_in_hand_is_not_read_again(monkeypatch) -> None:
    monkeypatch.setattr(budget._tracker, "get_state", AsyncMock(return_value=None))
    db = MagicMock(execute=AsyncMock())
    row = MagicMock(budget_mode="dollars", budget_spent=1, budget_limit=5, tokens_spent=0, token_limit=None)
    row.alert_threshold = 0.8

    remaining, over, alert = await budget.BudgetService().check_budget(db, "agent", "company", row=row)

    assert (remaining, over, alert) == (4, False, False)
    db.execute.assert_not_awaited()


def _assigned_item(company_id: uuid.UUID, index: int, person: uuid.UUID, agent: uuid.UUID, target: uuid.UUID):
    item = _work_item(company_id)
    item.assignee_type = "agent" if index % 2 else "user"
    item.assignee_agent_id, item.assignee_user_id = (agent, None) if index % 2 else (None, person)
    item.outgoing_relations = [LLCWorkItemRelation(id=uuid.uuid4(), target_id=target, relation_type="blocks")]
    return item


@pytest.mark.asyncio
async def test_a_page_of_work_items_reads_names_and_targets_once(database) -> None:
    engine, maker = database
    company, person, agent = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    mine, foreign = _work_item(company), _work_item(uuid.uuid4())
    await _store(
        maker,
        User(id=person, email="u@example.com", username="ada", display_name="Ada"),
        AgentOrgNode(id=agent, agent_id="bot-1", name="Bot", org_role="worker", company_id=company),
        mine,
        foreign,
    )
    counts = []
    for rows in (1, 20):
        targets = [mine.id, mine.id, foreign.id]
        page = [_assigned_item(company, n, person, agent, targets[n % 3]) for n in range(rows)]
        async with maker() as db:
            with count_statements(engine) as sent:
                answered = await work_items._items_to_dicts(page, db)
        counts.append(len(sent))

    assert counts == [2, 2]
    assert [a["assignee_display"]["name"] for a in answered[:2]] == ["Ada", "Bot"]
    assert [a["relations"][0]["target_title"] for a in answered[:3]] == ["item", "item", None]


@pytest.mark.asyncio
async def test_an_assignee_id_in_the_clients_spelling_still_finds_its_name(database) -> None:
    _, maker = database
    person, item = uuid.uuid4(), _work_item(uuid.uuid4())
    await _store(maker, User(id=person, email="u@example.com", username="ada", display_name="Ada"))
    item.assignee_type, item.assignee_user_id = "user", person
    async with maker() as db:
        names = await work_items._assignee_names([item], db)
    item.assignee_user_id = str(person).upper()

    assert work_items._assignee_display(item, names)["name"] == "Ada"
