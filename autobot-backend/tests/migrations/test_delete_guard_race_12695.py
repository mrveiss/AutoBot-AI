# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A delete that overlaps with a new child waits for it, on two real sessions (#12695).

Session A adds a child and keeps its transaction open; session B deletes the parent. B must be seen waiting on A
(``pg_blocking_pids``), and once A commits:

* the goal is not deleted, because the child is counted. Without the lock the count reads zero and the cascade
  of ``parent_goal_id`` deletes the new goal;
* the portfolio is not deleted, for the same reason. Without the lock its new program loses its portfolio;
* the sprint is deleted and the new board no longer names it. ``llc_boards.sprint_id`` has no foreign key, so
  only the lock taken where a board is created makes the delete wait.

The routes commit by themselves, so session A runs them with ``commit`` replaced by ``flush``.

Real Postgres only (``AUTOBOT_MIGRATION_TEST_ADMIN_URL``).
"""

import asyncio
import uuid
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.migrations.conftest import requires_postgres, run_alembic
from tests.migrations.test_membership_lock_19985 import _backend_pid, _wait_until_blocked_on

pytestmark = [pytest.mark.asyncio, pytest.mark.migration_gate, requires_postgres]


@pytest.fixture()
async def maker(fresh_db_url):
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _context(company: uuid.UUID):  # noqa: ANN202
    from user_management.services import TenantContext

    return TenantContext(org_id=company, user_id=uuid.uuid4(), is_platform_admin=False)


async def _delete_after(maker, add_child, delete_parent):  # noqa: ANN001, ANN202
    """Run *delete_parent* while *add_child* is uncommitted; commit the child once the delete waits for it."""
    async with maker() as a:
        await add_child(a)
        pid = await _backend_pid(a)
        late = asyncio.create_task(delete_parent())
        try:
            await _wait_until_blocked_on(maker, pid, late)
            await a.commit()
            return await late
        finally:
            if not late.done():
                late.cancel()
                await asyncio.gather(late, return_exceptions=True)


async def test_a_goal_added_during_the_delete_is_kept(maker):  # noqa: ANN001
    from llc.models.goal import LLCGoal
    from llc.services.goal import GoalService

    company, parent = str(uuid.uuid4()), uuid.uuid4()
    async with maker() as session:
        session.add(LLCGoal(id=parent, company_id=company, title="parent", level="vision", status="draft"))
        await session.commit()

    async def add_child(session):  # noqa: ANN001
        session.add(LLCGoal(company_id=company, title="child", level="mission", status="draft", parent_goal_id=parent))
        await session.flush()

    async def delete_parent():
        async with maker() as session:
            try:
                await GoalService().delete(session, parent)
            except HTTPException as refused:
                await session.rollback()
                return refused.status_code, refused.detail["contains"]
            await session.commit()
            return "deleted"

    assert await _delete_after(maker, add_child, delete_parent) == (409, {"goals": 1})
    async with maker() as session:
        titles = (await session.execute(sa.select(LLCGoal.title).order_by(LLCGoal.title))).scalars().all()
    assert titles == ["child", "parent"]


async def test_a_program_added_during_the_portfolio_delete_is_kept(maker):  # noqa: ANN001
    from llc.api import sprints as sprints_api
    from llc.models.sprint import LLCPortfolio, LLCProgram

    company, portfolio = uuid.uuid4(), uuid.uuid4()
    ctx = _context(company)
    async with maker() as session:
        session.add(LLCPortfolio(id=portfolio, company_id=company, name="portfolio", status="active"))
        await session.commit()

    async def add_program(session):  # noqa: ANN001
        with patch.object(session, "commit", session.flush):
            await sprints_api.create_program(portfolio, sprints_api.ProgramCreate(name="program"), session, {}, ctx)

    async def delete_portfolio():
        async with maker() as session:
            with pytest.raises(HTTPException) as refused:
                await sprints_api.delete_portfolio(portfolio, session, {}, ctx)
            await session.rollback()
            return refused.value.status_code, refused.value.detail["contains"]

    assert await _delete_after(maker, add_program, delete_portfolio) == (409, {"programs": 1})
    async with maker() as session:
        assert (await session.execute(sa.select(LLCProgram.portfolio_id))).scalars().all() == [portfolio]


async def test_a_board_added_during_the_sprint_delete_does_not_keep_its_id(maker):  # noqa: ANN001
    from llc.api import boards as boards_api
    from llc.api import sprints as sprints_api
    from llc.models.board import LLCBoard
    from llc.models.sprint import LLCProject, LLCSprint
    from llc.services.board import BoardService

    company, project, sprint = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ctx = _context(company)
    async with maker() as session:
        session.add(LLCProject(id=project, company_id=company, name="project"))
        await session.flush()
        session.add(LLCSprint(id=sprint, company_id=company, project_id=project, name="sprint", status="planning"))
        await session.commit()

    async def add_board(session):  # noqa: ANN001
        body = boards_api.SprintBoardRequest(company_id=str(company), sprint_id=str(sprint))
        with patch.object(session, "commit", session.flush):
            await boards_api.create_sprint_board(body, session, BoardService(), {}, ctx)

    async def delete_sprint():
        async with maker() as session:
            await sprints_api.delete_sprint(sprint, session, {}, ctx)
            return "deleted"

    with patch("llc.kb.collections.KbCollectionManager.drop_collection", AsyncMock()):
        assert await _delete_after(maker, add_board, delete_sprint) == "deleted"
    async with maker() as session:
        assert (await session.execute(sa.select(LLCBoard.sprint_id))).scalars().all() == [None]
        assert (await session.execute(sa.select(sa.func.count()).select_from(LLCSprint))).scalar_one() == 0
