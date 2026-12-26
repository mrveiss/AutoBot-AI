# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting in the company hierarchy: nothing below is lost or left pointing at a deleted row (#12695).

The routes run against a real session. SQLite has no row locks; the overlap of a delete with a new child is
tested on Postgres in ``tests/migrations/test_delete_guard_race_12695.py``.
"""

import uuid
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.api import boards as boards_api
from llc.api import goals as goals_api
from llc.api import sprints as sprints_api
from llc.models.board import LLCBoard, LLCBoardColumn
from llc.models.enums import BoardType, WorkItemStatus, WorkItemType
from llc.models.goal import GoalLevel, GoalStatus, LLCGoal
from llc.models.sprint import LLCPortfolio, LLCProgram, LLCProject, LLCSprint
from llc.models.work_item import LLCWorkItem
from llc.services.board import BoardService
from llc.services.project_disposal import dispose
from llc.tests import _e2e_harness as harness
from user_management.services import TenantContext

COMPANY = uuid.uuid4()
CTX = TenantContext(org_id=COMPANY, user_id=uuid.uuid4(), is_platform_admin=False)
STRANGER = TenantContext(org_id=uuid.uuid4(), user_id=uuid.uuid4(), is_platform_admin=False)
_EXTRA = [LLCPortfolio, LLCProgram, LLCSprint, LLCBoard, LLCBoardColumn]


@pytest_asyncio.fixture
async def factory():  # noqa: ANN201
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    extra = [model.__table__ for model in _EXTRA]
    for table in extra:
        harness._scrub_pg_server_defaults(table)
        harness._rebind_enums_by_value(table)
        harness._clientside_timestamps(table)
    tables = harness.loop_tables() + extra
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: harness.Base.metadata.create_all(sync_conn, tables=tables))
    yield async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )
    await engine.dispose()


async def _add(factory, *rows) -> None:  # noqa: ANN001
    """Commit *rows* one at a time, so a parent exists before its child."""
    async with factory() as session:
        for row in rows:
            session.add(row)
            await session.flush()
        await session.commit()


async def _count(factory, model) -> int:  # noqa: ANN001
    async with factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def _refusal(factory, route, row_id, ctx=CTX) -> HTTPException:  # noqa: ANN001
    async with factory() as session:
        with pytest.raises(HTTPException) as refused:
            await route(row_id, session, {}, ctx)
        await session.rollback()
    return refused.value


def _portfolio() -> LLCPortfolio:
    return LLCPortfolio(id=uuid.uuid4(), company_id=COMPANY, name="Portfolio", status="active")


def _program(portfolio_id=None) -> LLCProgram:  # noqa: ANN001
    return LLCProgram(id=uuid.uuid4(), company_id=COMPANY, portfolio_id=portfolio_id, name="Program", status="active")


def _goal(level: GoalLevel, parent_id=None) -> LLCGoal:  # noqa: ANN001
    return LLCGoal(
        id=uuid.uuid4(),
        company_id=str(COMPANY),
        title=level.value,
        level=level.value,
        status=GoalStatus.DRAFT.value,
        parent_goal_id=parent_id,
    )


async def test_a_portfolio_with_programs_is_not_deleted(factory) -> None:  # noqa: ANN001
    portfolio = _portfolio()
    await _add(factory, portfolio, _program(portfolio.id), _program(portfolio.id), _program())

    refused = await _refusal(factory, sprints_api.delete_portfolio, portfolio.id)

    assert refused.status_code == 409
    assert refused.detail["code"] == "not_empty"
    assert refused.detail["contains"] == {"programs": 2}
    assert await _count(factory, LLCPortfolio) == 1


async def test_a_program_with_projects_is_not_deleted(factory) -> None:  # noqa: ANN001
    program = _program()
    await _add(factory, program, LLCProject(id=uuid.uuid4(), company_id=COMPANY, program_id=program.id, name="P"))

    refused = await _refusal(factory, sprints_api.delete_program, program.id)

    assert refused.status_code == 409
    assert refused.detail["contains"] == {"projects": 1}
    assert await _count(factory, LLCProgram) == 1


async def test_a_goal_with_goals_below_it_is_not_deleted(factory) -> None:  # noqa: ANN001
    vision = _goal(GoalLevel.VISION)
    mission = _goal(GoalLevel.MISSION, vision.id)
    await _add(factory, vision, mission, _goal(GoalLevel.OBJECTIVE, mission.id))

    refused = await _refusal(factory, goals_api.delete_goal, vision.id)

    assert refused.status_code == 409
    assert refused.detail["contains"] == {"goals": 2}
    assert await _count(factory, LLCGoal) == 3


@pytest.mark.parametrize("kind", ["portfolio", "program", "goal"])
async def test_an_empty_one_is_deleted(factory, kind) -> None:  # noqa: ANN001
    row, route = {
        "portfolio": (_portfolio(), sprints_api.delete_portfolio),
        "program": (_program(), sprints_api.delete_program),
        "goal": (_goal(GoalLevel.VISION), goals_api.delete_goal),
    }[kind]
    await _add(factory, row)
    with patch("llc.services.goal.GoalService._schedule_post_commit_chromadb_delete"):
        async with factory() as session:
            await route(row.id, session, {}, CTX)
            await session.commit()
    assert await _count(factory, type(row)) == 0


async def test_another_company_gets_404_and_not_the_number_inside(factory) -> None:  # noqa: ANN001
    portfolio = _portfolio()
    await _add(factory, portfolio, _program(portfolio.id))
    refused = await _refusal(factory, sprints_api.delete_portfolio, portfolio.id, STRANGER)
    assert (refused.status_code, refused.detail) == (404, "Portfolio not found")


async def test_deleting_a_sprint_takes_its_items_and_boards_out_of_it(factory) -> None:  # noqa: ANN001
    project = LLCProject(id=uuid.uuid4(), company_id=COMPANY, name="P")
    gone, kept = (
        LLCSprint(id=uuid.uuid4(), company_id=COMPANY, project_id=project.id, name=name, status="planning")
        for name in ("gone", "kept")
    )
    await _add(factory, project, gone, kept)
    async with factory() as session:
        boards = {
            sprint.id: await BoardService().get_or_create_sprint_board(session, str(COMPANY), str(sprint.id))
            for sprint in (gone, kept)
        }
        for number, sprint in enumerate((gone, kept), start=1):
            session.add(
                LLCWorkItem(
                    id=uuid.uuid4(),
                    company_id=COMPANY,
                    project_id=project.id,
                    sprint_id=sprint.id,
                    identifier=f"T-{number}",
                    title=sprint.name,
                    type=WorkItemType.TASK,
                    status=WorkItemStatus.READY,
                )
            )
        await session.commit()

    with patch("llc.kb.collections.KbCollectionManager.drop_collection", AsyncMock()):
        async with factory() as session:
            await sprints_api.delete_sprint(gone.id, session, {}, CTX)

    async with factory() as session:
        items = dict((await session.execute(select(LLCWorkItem.title, LLCWorkItem.sprint_id))).all())
        sprint_of = dict((await session.execute(select(LLCBoard.id, LLCBoard.sprint_id))).all())
        shown = await BoardService().get_board_items(session, str(boards[gone.id].id))
    assert items == {"gone": None, "kept": kept.id}
    assert sprint_of == {boards[gone.id].id: None, boards[kept.id].id: kept.id}
    assert boards[gone.id].type == BoardType.SPRINT
    assert [column["items"] for column in shown["columns"]] == [[] for _ in shown["columns"]]  # not the whole company


@pytest.mark.parametrize("whose", ["another company's", "nobody's"])
async def test_no_board_is_created_for_a_sprint_the_company_does_not_have(factory, whose) -> None:  # noqa: ANN001
    sprint_id = uuid.uuid4()
    if whose == "another company's":
        project = LLCProject(id=uuid.uuid4(), company_id=STRANGER.org_id, name="P")
        sprint = LLCSprint(id=sprint_id, company_id=STRANGER.org_id, project_id=project.id, name="S", status="planning")
        await _add(factory, project, sprint)
    body = boards_api.SprintBoardRequest(company_id=str(COMPANY), sprint_id=str(sprint_id))

    async with factory() as session:
        with pytest.raises(HTTPException) as refused:
            await boards_api.create_sprint_board(body, session, BoardService(), {}, CTX)
        await session.rollback()

    assert (refused.value.status_code, refused.value.detail) == (404, "Sprint not found")
    assert await _count(factory, LLCBoard) == 0


@pytest.mark.parametrize("whose", ["another company's", "nobody's"])
async def test_no_board_is_created_for_a_project_the_company_does_not_have(factory, whose) -> None:  # noqa: ANN001
    project_id = uuid.uuid4()
    if whose == "another company's":
        await _add(factory, LLCProject(id=project_id, company_id=STRANGER.org_id, name="P"))
    body = boards_api.KanbanBoardRequest(company_id=str(COMPANY), project_id=str(project_id))

    async with factory() as session:
        with pytest.raises(HTTPException) as refused:
            await boards_api.create_kanban_board(body, session, BoardService(), {}, CTX)
        await session.rollback()

    assert (refused.value.status_code, refused.value.detail) == (404, "Project not found")
    assert await _count(factory, LLCBoard) == 0


async def test_a_program_does_not_move_into_a_portfolio_of_another_company(factory) -> None:  # noqa: ANN001
    """Otherwise a stranger's program would be counted, and would keep the owner from deleting the portfolio."""
    portfolio = _portfolio()
    foreign = LLCProgram(id=uuid.uuid4(), company_id=STRANGER.org_id, name="Program", status="active")
    await _add(factory, portfolio, foreign)
    body = sprints_api.ProgramUpdate(portfolio_id=portfolio.id)

    async with factory() as session:
        with pytest.raises(HTTPException) as refused:
            await sprints_api.update_program(foreign.id, body, session, {}, STRANGER)
        await session.rollback()

    assert (refused.value.status_code, refused.value.detail) == (404, "Portfolio not found")
    async with factory() as session:
        assert (await session.execute(select(LLCProgram.portfolio_id))).scalars().all() == [None]


async def test_disposing_of_a_project_takes_boards_out_of_it_and_its_sprints(factory) -> None:  # noqa: ANN001
    project = LLCProject(id=uuid.uuid4(), company_id=COMPANY, name="P")
    kept = LLCProject(id=uuid.uuid4(), company_id=COMPANY, name="Kept")
    sprint = LLCSprint(id=uuid.uuid4(), company_id=COMPANY, project_id=project.id, name="S", status="planning")
    await _add(factory, project, kept, sprint)
    async with factory() as session:
        await BoardService().get_or_create_sprint_board(session, str(COMPANY), str(sprint.id), name="sprint")
        own = await BoardService().get_or_create_kanban(session, str(COMPANY), str(project.id), name="project")
        await BoardService().get_or_create_kanban(session, str(COMPANY), str(kept.id), name="kept")
        session.add(
            LLCWorkItem(
                id=uuid.uuid4(),
                company_id=COMPANY,
                project_id=kept.id,
                identifier="T-1",
                title="kept",
                type=WorkItemType.TASK,
                status=WorkItemStatus.READY,
            )
        )
        await session.commit()

    with (
        patch("llc.services.project_disposal.get_attachment_service") as attachments,
        patch("llc.services.project_disposal._drop_kb_after_commit"),
    ):
        attachments.return_value.record_removals_for_work_items = AsyncMock(return_value=("root", []))
        async with factory() as session:
            await dispose(await session.get(LLCProject, project.id), session)
            await session.commit()

    async with factory() as session:
        boards = (await session.execute(select(LLCBoard.name, LLCBoard.project_id, LLCBoard.sprint_id))).all()
        shown = await BoardService().get_board_items(session, str(own.id))
    assert [column["items"] for column in shown["columns"]] == [[] for _ in shown["columns"]]  # not the whole company
    assert {tuple(board) for board in boards} == {
        ("sprint", None, None),
        ("project", None, None),
        ("kept", kept.id, None),
    }
    assert await _count(factory, LLCSprint) == 0


_ID = uuid.uuid4()


@pytest.mark.parametrize(
    ("module", "call", "lock"),
    [
        (sprints_api, lambda s: sprints_api.delete_portfolio(_ID, s, {}, CTX), "delete"),
        (sprints_api, lambda s: sprints_api.delete_program(_ID, s, {}, CTX), "delete"),
        (sprints_api, lambda s: sprints_api.delete_sprint(_ID, s, {}, CTX), "delete"),
        (
            sprints_api,
            lambda s: sprints_api.create_program(_ID, sprints_api.ProgramCreate(name="P"), s, {}, CTX),
            "keep",
        ),
        (
            sprints_api,
            lambda s: sprints_api.create_project(_ID, sprints_api.ProjectCreate(name="P"), s, {}, CTX),
            "keep",
        ),
        (
            boards_api,
            lambda s: boards_api.create_sprint_board(
                boards_api.SprintBoardRequest(company_id=str(COMPANY), sprint_id=str(_ID)), s, BoardService(), {}, CTX
            ),
            "keep",
        ),
        (
            boards_api,
            lambda s: boards_api.create_kanban_board(
                boards_api.KanbanBoardRequest(company_id=str(COMPANY), project_id=str(_ID)), s, BoardService(), {}, CTX
            ),
            "keep",
        ),
    ],
    ids=[
        "delete-portfolio",
        "delete-program",
        "delete-sprint",
        "create-program",
        "create-project",
        "create-sprint-board",
        "create-kanban-board",
    ],
)
async def test_each_route_locks_the_parent_row(module, call, lock) -> None:  # noqa: ANN001
    """SQLite ignores row locks, so what is checked is that the route asks for the right one."""
    load = AsyncMock(side_effect=HTTPException(status_code=404, detail="stop here"))
    with patch.object(module, "load_in_org", load), pytest.raises(HTTPException):
        await call(AsyncMock())
    assert load.await_args.args[2] == _ID
    assert load.await_args.kwargs == {"lock": lock}
