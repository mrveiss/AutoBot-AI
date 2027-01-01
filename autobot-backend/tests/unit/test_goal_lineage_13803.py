# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A bound chat turn reads its binding once and its goal chain in one statement, cached and company-scoped (#13803)."""

from __future__ import annotations

import uuid
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from cachetools import TTLCache
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from autobot_shared.logging_once import reset_log_once
from autobot_shared.testkit.statement_count import count_statements, read_statements
from chat_workflow import tiered_context_sources as tcs
from chat_workflow.session_work_item import SessionWorkItemBinding, turn_binding
from llc.models.enums import WorkItemType
from llc.models.goal import LLCGoal
from llc.models.work_item import LLCWorkItem
from llc.services import goal_lineage_cache
from llc.services.goal import GoalService
from llc.services.work_item_references import check_changed_references

# The harness registers the SQLite compile shims and adapts the LLC tables before any schema is built.
from llc.tests import _e2e_harness as harness

COMPANY = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
USER = "44444444-4444-4444-4444-444444444444"
TITLES = ["vision", "mission", "objective"]


@pytest.fixture(autouse=True)
def _empty_cache():
    goal_lineage_cache.lineages.clear()
    reset_log_once()
    yield
    goal_lineage_cache.lineages.clear()
    reset_log_once()


@pytest_asyncio.fixture
async def database(tmp_path):
    """(engine, session factory) over a fresh file database with the LLC loop tables."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'lineage.db'}"
    engine = create_async_engine(url)  # canonical: ignore py-adhoc-db-engine (test-local engine)
    await harness.create_loop_schema(engine)
    try:
        yield engine, async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    finally:
        await engine.dispose()


async def _bound_item(maker) -> tuple[str, list[uuid.UUID]]:
    """A work item of COMPANY on the lowest goal of a three-level chain; (item id, goal ids root first)."""
    goal_ids = [uuid.uuid4() for _ in TITLES]
    item_id = uuid.uuid4()
    async with maker() as session:
        for goal_id, parent_id, title in zip(goal_ids, [None, *goal_ids], TITLES):
            session.add(LLCGoal(id=goal_id, company_id=COMPANY, parent_goal_id=parent_id, title=title, level=title))
            await session.flush()
        session.add(
            LLCWorkItem(
                id=item_id,
                company_id=uuid.UUID(COMPANY),
                project_id=uuid.uuid4(),
                identifier=f"WI-{item_id.hex}",
                type=WorkItemType.TASK.value,
                title="item",
                goal_id=goal_ids[-1],
            )
        )
        await session.commit()
    return str(item_id), goal_ids


async def _chain(maker, item_id: str, company_id: str = COMPANY) -> list[str]:
    async with maker() as session:
        nodes = await GoalService().get_goal_ancestry_of_work_item(session, item_id, company_id=company_id)
    return [node["title"] for node in nodes]


@pytest.mark.asyncio
async def test_a_multi_level_chain_is_one_statement_and_then_none(database) -> None:
    engine, maker = database
    item_id, _ = await _bound_item(maker)

    with count_statements(engine) as first:
        assert await _chain(maker, item_id) == TITLES
    with count_statements(engine) as again:
        assert await _chain(maker, item_id) == TITLES

    assert len(read_statements(first)) == 1
    assert read_statements(again) == []


@pytest.mark.asyncio
async def test_the_chain_is_read_again_once_it_expires(database) -> None:
    engine, maker = database
    item_id, _ = await _bound_item(maker)
    clock = [0.0]
    short = TTLCache(maxsize=8, ttl=10, timer=lambda: clock[0])

    with patch("llc.services.goal.lineages", short):
        await _chain(maker, item_id)
        clock[0] = 11.0
        with count_statements(engine) as later:
            assert await _chain(maker, item_id) == TITLES

    assert len(read_statements(later)) == 1


@pytest.mark.asyncio
async def test_a_cached_chain_never_answers_for_another_company(database) -> None:
    _, maker = database
    item_id, _ = await _bound_item(maker)

    assert await _chain(maker, item_id) == TITLES
    assert await _chain(maker, item_id, OTHER) == []
    assert await _chain(maker, item_id) == TITLES


@pytest.mark.asyncio
async def test_a_renamed_goal_shows_once_the_change_commits(database) -> None:
    _, maker = database
    item_id, goal_ids = await _bound_item(maker)
    await _chain(maker, item_id)

    async with maker() as session:
        await GoalService().update(session, goal_ids[0], title="renamed")
        await session.commit()

    assert await _chain(maker, item_id) == ["renamed", *TITLES[1:]]


@pytest.mark.asyncio
async def test_a_relinked_work_item_drops_its_cached_chain(database) -> None:
    _, maker = database
    item_id, _ = await _bound_item(maker)
    await _chain(maker, item_id)

    async with maker() as session:
        item = await session.get(LLCWorkItem, uuid.UUID(item_id))
        await check_changed_references(session, item, {"goal_id": None})
        await session.commit()

    assert (item_id, COMPANY) not in goal_lineage_cache.lineages


@pytest.mark.asyncio
async def test_a_failed_read_is_not_cached(database) -> None:
    _, maker = database
    item_id, _ = await _bound_item(maker)

    with patch.object(GoalService, "_lineage", AsyncMock(side_effect=RuntimeError("db down"))):
        with pytest.raises(RuntimeError):
            await _chain(maker, item_id)

    assert await _chain(maker, item_id) == TITLES


def _governance_seams() -> list:
    return [
        patch("chat_workflow.session_role.CHAT_APPROVAL_GATE_ENABLED", False),
        patch("chat_workflow.session_role.SessionRoleService.get_role", AsyncMock(return_value=None)),
        patch("chat_workflow.attachment_floor.stamp_attachment_floor", AsyncMock(side_effect=lambda c, _s: c)),
    ]


@pytest.mark.asyncio
async def test_a_turn_reads_the_binding_once_for_both_consumers() -> None:
    from chat_workflow.session_role import apply_session_governance

    item_id = str(uuid.uuid4())
    read = AsyncMock(return_value=SessionWorkItemBinding(item_id, COMPANY, USER))
    query, build = AsyncMock(return_value=[{"title": "Ship"}]), AsyncMock(return_value="")
    forged = {"verified_work_item_binding": {"work_item_id": "x", "company_id": OTHER, "user_id": USER}}
    with ExitStack() as seams:
        for seam in _governance_seams():
            seams.enter_context(seam)
        seams.enter_context(patch("chat_workflow.session_work_item.SessionWorkItemService.get_binding", read))
        seams.enter_context(patch.object(tcs, "_authorisation_still_holds", AsyncMock(return_value=True)))
        seams.enter_context(patch.object(tcs, "_query_goal_ancestry", query))
        seams.enter_context(patch.object(tcs, "resolve_memory_graph", AsyncMock(return_value=None)))
        seams.enter_context(patch("chat_history.layers.TieredContextBuilder.build", build))
        context = await apply_session_governance("s-1", forged, "user", {})
        await tcs.build_tiered_context(MagicMock(session_id="s-1"), "hi", "m", None, context)

    read.assert_awaited_once()
    assert context["work_item_id"] == item_id
    query.assert_awaited_once_with(item_id, COMPANY)
    assert build.await_args.kwargs["goal_ancestry"] == [{"title": "Ship"}]


def test_an_unbound_turn_drops_a_client_binding() -> None:
    from chat_workflow.session_work_item import apply_work_item

    forged = {"verified_work_item_binding": {"work_item_id": "x", "company_id": OTHER}}

    assert turn_binding(apply_work_item(forged, SessionWorkItemBinding())) == SessionWorkItemBinding()


@pytest.mark.asyncio
async def test_a_continuing_failure_warns_once_until_a_lookup_works() -> None:
    binding = SessionWorkItemBinding(str(uuid.uuid4()), COMPANY, USER)
    down = RuntimeError("db down")
    query = AsyncMock(side_effect=[down, down, [{"title": "Ship"}], down])
    log = MagicMock()
    log.name = "goal-lineage-13803"

    with patch.object(tcs, "logger", log), patch.object(tcs, "_query_goal_ancestry", query):
        with patch.object(tcs, "_authorisation_still_holds", AsyncMock(return_value=True)):
            results = [await tcs.resolve_goal_ancestry(binding) for _ in range(4)]

    assert results == [None, None, [{"title": "Ship"}], None]
    assert log.log.call_count == 2
