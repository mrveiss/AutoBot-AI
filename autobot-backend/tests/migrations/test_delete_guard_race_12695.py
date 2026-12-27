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

The sessions take the locks the routes take; ``llc/tests/test_delete_guard_12695.py`` checks that each route asks for
them. The API package itself needs more dependencies than the migration gate installs.

Real Postgres only (``AUTOBOT_MIGRATION_TEST_ADMIN_URL``).
"""

import asyncio
import uuid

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
    from llc.models.sprint import LLCPortfolio, LLCProgram
    from llc.services.delete_guard import load_in_org, require_empty

    company, portfolio = uuid.uuid4(), uuid.uuid4()
    async with maker() as session:
        session.add(LLCPortfolio(id=portfolio, company_id=company, name="portfolio", status="active"))
        await session.commit()

    async def add_program(session):  # noqa: ANN001
        await load_in_org(session, LLCPortfolio, portfolio, company, "Portfolio", lock="keep")
        session.add(LLCProgram(company_id=company, portfolio_id=portfolio, name="program", status="active"))
        await session.flush()

    async def delete_portfolio():
        async with maker() as session:
            await load_in_org(session, LLCPortfolio, portfolio, company, "Portfolio", lock="delete")
            with pytest.raises(HTTPException) as refused:
                await require_empty(session, "programs", LLCProgram.portfolio_id, portfolio)
            await session.rollback()
            return refused.value.status_code, refused.value.detail["contains"]

    assert await _delete_after(maker, add_program, delete_portfolio) == (409, {"programs": 1})


async def test_a_board_added_during_the_sprint_delete_does_not_keep_its_id(maker):  # noqa: ANN001
    from llc.models.board import LLCBoard
    from llc.models.enums import BoardType
    from llc.models.sprint import LLCProject, LLCSprint
    from llc.services.delete_guard import load_in_org, release_sprints

    company, project, sprint = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with maker() as session:
        session.add(LLCProject(id=project, company_id=company, name="project"))
        await session.flush()
        session.add(LLCSprint(id=sprint, company_id=company, project_id=project, name="sprint", status="planning"))
        await session.commit()

    async def add_board(session):  # noqa: ANN001
        await load_in_org(session, LLCSprint, sprint, company, "Sprint", lock="keep")
        session.add(LLCBoard(company_id=company, sprint_id=sprint, type=BoardType.SPRINT, name="board"))
        await session.flush()

    async def delete_sprint():
        async with maker() as session:
            row = await load_in_org(session, LLCSprint, sprint, company, "Sprint", lock="delete")
            await release_sprints(session, [sprint])
            await session.delete(row)
            await session.commit()
            return "deleted"

    assert await _delete_after(maker, add_board, delete_sprint) == "deleted"
    async with maker() as session:
        assert (await session.execute(sa.select(LLCBoard.sprint_id))).scalars().all() == [None]
        assert (await session.execute(sa.select(sa.func.count()).select_from(LLCSprint))).scalar_one() == 0
