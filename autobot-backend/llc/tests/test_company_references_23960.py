# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two companies: a write that names the other's sprint or goal is a 404 and writes nothing (#23960).

The second half is #16000: the work-item methods that take a lock refuse the other company's item themselves.
The routes and services run against a real session.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.api import backlog as backlog_api
from llc.api import goals as goals_api
from llc.api import sprints as sprints_api
from llc.api import work_items as work_items_api
from llc.models.enums import WorkItemPriority, WorkItemStatus, WorkItemType
from llc.models.goal import GoalLevel, GoalStatus, LLCGoal
from llc.models.sprint import LLCProgram, LLCProject, LLCSprint
from llc.models.work_item import LLCWorkItem
from llc.scheduler.liveness_monitor import LivenessMonitor
from llc.services.work_item_service import WorkItemService
from llc.tests import _e2e_harness as harness
from user_management.services import TenantContext

OURS, THEIRS = uuid.uuid4(), uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(org_id=OURS, user_id=USER, is_platform_admin=False)
CALLER = {"id": str(USER)}
PROJECT, SPRINT, GOAL = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
THEIR_SPRINT, THEIR_GOAL = uuid.uuid4(), uuid.uuid4()
MISSING = uuid.uuid4()
_BAD = [
    ("sprint_id", THEIR_SPRINT, "Sprint not found"),
    ("sprint_id", MISSING, "Sprint not found"),
    ("goal_id", THEIR_GOAL, "Goal not found"),
    ("goal_id", MISSING, "Goal not found"),
]
_BAD_IDS = ["their-sprint", "no-sprint", "their-goal", "no-goal"]


def _sprint(row_id: uuid.UUID, company: uuid.UUID) -> LLCSprint:
    return LLCSprint(id=row_id, company_id=company, project_id=PROJECT, name="S", status="planning")


def _goal(row_id: uuid.UUID, company: uuid.UUID) -> LLCGoal:
    return LLCGoal(
        id=row_id, company_id=str(company), title="G", level=GoalLevel.VISION.value, status=GoalStatus.DRAFT.value
    )


def _item(title: str, company: uuid.UUID = OURS, **fields) -> LLCWorkItem:  # noqa: ANN003
    values = {
        "id": uuid.uuid4(),
        "project_id": PROJECT,
        "identifier": f"T-{title}",
        "type": WorkItemType.TASK,
        "status": WorkItemStatus.READY,
        "version": 1,
        "priority": WorkItemPriority.MEDIUM,
        "labels": [],  # its default is Postgres-only, so the harness drops it
    }
    return LLCWorkItem(company_id=company, title=title, **(values | fields))


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):  # noqa: ANN001, ANN202
    no_redis = AsyncMock(return_value=None)
    monkeypatch.setattr("llc.services.activity_log.get_async_redis_client", no_redis)
    monkeypatch.setattr("llc.services.work_item_service.get_async_redis_client", no_redis)
    with patch("live_event_manager.publish_live_event", AsyncMock()):
        yield


@pytest_asyncio.fixture
async def factory():  # noqa: ANN201
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    extra = [LLCProgram.__table__, LLCSprint.__table__]
    for table in extra:
        harness._scrub_pg_server_defaults(table)
        harness._rebind_enums_by_value(table)
        harness._clientside_timestamps(table)
    tables = harness.loop_tables() + extra
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: harness.Base.metadata.create_all(sync_conn, tables=tables))
    made = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )
    await _add(made, LLCProject(id=PROJECT, company_id=OURS, name="P"))
    await _add(made, _sprint(SPRINT, OURS), _sprint(THEIR_SPRINT, THEIRS), _goal(GOAL, OURS), _goal(THEIR_GOAL, THEIRS))
    yield made
    await engine.dispose()


async def _add(factory, *rows) -> None:  # noqa: ANN001
    async with factory() as session:
        session.add_all(rows)
        await session.commit()


async def _rows(factory, model) -> list:  # noqa: ANN001
    async with factory() as session:
        return list((await session.execute(select(model))).scalars().all())


async def _refused(factory, call) -> HTTPException:  # noqa: ANN001
    """The refusal of *call*. The session is committed after it, so anything the route left in it would show."""
    async with factory() as session:
        with pytest.raises(HTTPException) as refused:
            await call(session)
        await session.commit()
    return refused.value


def _create(**fields):  # noqa: ANN003, ANN202
    body = work_items_api.WorkItemCreate(
        company_id=str(OURS), type=WorkItemType.TASK, title="New", project_id=str(PROJECT), **fields
    )
    return lambda session: work_items_api.create_work_item(body, session, CALLER, CTX)


@pytest.mark.parametrize(("field", "value", "detail"), _BAD, ids=_BAD_IDS)
async def test_a_new_item_names_only_a_sprint_and_goal_of_its_company(
    factory, field, value, detail
) -> None:  # noqa: ANN001
    refused = await _refused(factory, _create(**{field: str(value)}))

    assert (refused.status_code, refused.detail) == (404, detail)
    assert await _rows(factory, LLCWorkItem) == []


async def test_a_new_item_keeps_its_own_sprint_and_goal(factory) -> None:  # noqa: ANN001
    async with factory() as session:
        with patch.object(work_items_api, "_item_to_dict", AsyncMock(return_value={})):
            await _create(sprint_id=str(SPRINT), goal_id=str(GOAL))(session)

    (item,) = await _rows(factory, LLCWorkItem)
    assert (item.sprint_id, item.goal_id) == (SPRINT, GOAL)


@pytest.mark.parametrize(("field", "value", "detail"), _BAD, ids=_BAD_IDS)
async def test_a_changed_item_names_only_a_sprint_and_goal_of_its_company(
    factory, field, value, detail
) -> None:  # noqa: ANN001
    item = _item("a", sprint_id=SPRINT, goal_id=GOAL)
    await _add(factory, item)
    body = work_items_api.WorkItemUpdate(title="Changed", assignee_user_id=str(USER), **{field: str(value)})

    with patch.object(work_items_api, "require_member_targets", AsyncMock()):
        refused = await _refused(
            factory, lambda session: work_items_api.update_work_item(str(item.id), body, session, CALLER, CTX)
        )

    assert (refused.status_code, refused.detail) == (404, detail)
    (kept,) = await _rows(factory, LLCWorkItem)
    assert (kept.title, kept.sprint_id, kept.goal_id, kept.assignee_user_id) == ("a", SPRINT, GOAL, None)


async def test_a_changed_item_takes_its_own_sprint_and_goal(factory) -> None:  # noqa: ANN001
    item = _item("a")
    await _add(factory, item)
    async with factory() as session:
        await WorkItemService().update(
            session, str(item.id), sprint_id=str(SPRINT), goal_id=str(GOAL), company_id=str(OURS)
        )
        await session.commit()

    (changed,) = await _rows(factory, LLCWorkItem)
    assert (changed.sprint_id, changed.goal_id) == (SPRINT, GOAL)


@pytest.mark.parametrize("sprint", [THEIR_SPRINT, MISSING], ids=["their-sprint", "no-sprint"])
async def test_backlog_items_go_only_into_a_sprint_of_their_company(factory, sprint) -> None:  # noqa: ANN001
    item = _item("a")
    await _add(factory, item)
    body = backlog_api.BulkAssignSprintRequest(
        company_id=str(OURS), work_item_ids=[str(item.id)], sprint_id=str(sprint)
    )

    refused = await _refused(factory, lambda session: backlog_api.bulk_assign_sprint(body, session, CALLER, CTX))

    assert (refused.status_code, refused.detail) == (404, "Sprint not found")
    assert [row.sprint_id for row in await _rows(factory, LLCWorkItem)] == [None]


@pytest.mark.parametrize("goal", [THEIR_GOAL, MISSING], ids=["their-goal", "no-goal"])
async def test_a_project_names_only_a_goal_of_its_company(factory, goal) -> None:  # noqa: ANN001
    program = LLCProgram(id=uuid.uuid4(), company_id=OURS, name="Program", status="active")
    await _add(factory, program)
    body = sprints_api.ProjectCreate(name="New", goal_id=goal)

    refused = await _refused(factory, lambda s: sprints_api.create_project(program.id, body, s, CALLER, CTX))

    assert (refused.status_code, refused.detail) == (404, "Goal not found")
    assert [project.id for project in await _rows(factory, LLCProject)] == [PROJECT]


async def test_a_goal_lists_only_the_items_of_its_own_company(factory) -> None:  # noqa: ANN001
    """The other company's item got our goal before the check existed."""
    ours = _item("ours", goal_id=GOAL)
    await _add(factory, ours, _item("theirs", THEIRS, goal_id=GOAL))
    async with factory() as session:
        listed = await goals_api.list_tasks_for_goal(GOAL, session, CALLER, CTX)
    assert [str(row.id) for row in listed] == [str(ours.id)]


@pytest.mark.parametrize(("stored", "copied"), [(GOAL, GOAL), (THEIR_GOAL, None)], ids=["own", "theirs"])
async def test_a_copied_goal_is_left_out_when_it_is_another_companys(factory, stored, copied) -> None:  # noqa: ANN001
    """A subtask takes its parent's goal, and a recovery item the stuck item's: neither fails on an old wrong one."""
    parent = _item("parent", goal_id=stored)
    await _add(factory, parent)
    async with factory() as session:
        subtask = await WorkItemService().create(
            session, str(OURS), WorkItemType.SUBTASK, "Sub", project_id=str(PROJECT), parent_id=str(parent.id)
        )
        with patch.object(LivenessMonitor, "_resolve_manager", AsyncMock(return_value=None)):
            await LivenessMonitor(poll_interval=9999)._create_recovery_item(
                session, SimpleNamespace(id=uuid.uuid4()), parent, str(OURS), str(uuid.uuid4())
            )
        await session.commit()

    (bug,) = [row for row in await _rows(factory, LLCWorkItem) if row.type == WorkItemType.BUG]
    assert (subtask.goal_id, bug.goal_id) == (copied, copied)


_AGENT = str(uuid.uuid4())
_LOCKING = {
    "checkout": lambda svc, s, i: svc.checkout(s, i, _AGENT, company_id=str(OURS)),
    "release": lambda svc, s, i: svc.release(s, i, _AGENT, company_id=str(OURS)),
    "claim": lambda svc, s, i: svc.claim_human(s, i, str(USER), str(OURS)),
    "unclaim": lambda svc, s, i: svc.unclaim_human(s, i, str(USER), str(OURS)),
    "enable-coworking": lambda svc, s, i: svc.enable_coworking(
        s, i, "user", str(OURS), co_worker_user_id=str(USER), caller_role="owner"
    ),
    "disable-coworking": lambda svc, s, i: svc.disable_coworking(s, i, str(OURS), caller_role="owner"),
}


@pytest.mark.parametrize("call", list(_LOCKING.values()), ids=list(_LOCKING))
async def test_a_method_that_locks_an_item_refuses_another_companys(factory, call) -> None:  # noqa: ANN001
    """#16000: the same "not found" as for an item that does not exist, without help from the caller."""
    item = _item("theirs", THEIRS)
    await _add(factory, item)
    async with factory() as session:
        with pytest.raises(ValueError, match="not found"):
            await call(WorkItemService(), session, str(item.id))
        await session.commit()

    (kept,) = await _rows(factory, LLCWorkItem)
    assert (kept.version, kept.assignee_agent_id, kept.assignee_user_id) == (1, None, None)


async def test_a_refused_checkout_gives_its_redis_lock_back(factory) -> None:  # noqa: ANN001
    """The lock was taken before the row was read, so the other company's item must not stay blocked by it."""
    item = _item("theirs", THEIRS)
    await _add(factory, item)
    redis, dropped = AsyncMock(set=AsyncMock(return_value=True)), AsyncMock()
    module = "llc.services.work_item_service"
    async with factory() as session:
        with (
            patch(f"{module}.get_async_redis_client", AsyncMock(return_value=redis)),
            patch(f"{module}.drop_fence", dropped),
        ):
            with pytest.raises(ValueError, match="not found"):
                await WorkItemService().checkout(session, str(item.id), _AGENT, run_id="r", company_id=str(OURS))
    dropped.assert_awaited_once_with(redis, f"llc:checkout:{item.id}", f"{_AGENT}#r", True)
