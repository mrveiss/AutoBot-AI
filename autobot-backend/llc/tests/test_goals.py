# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for LLCGoal model, GoalService, and /llc/goals API routes (GH#8212)."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from llc.models.goal import GoalLevel, GoalStatus, LLCGoal
from llc.services.activity_log import LLCActivityLogService
from llc.services.goal import GoalService

# ----------------------------------------------------------------- Fixtures


@pytest.fixture
def svc() -> GoalService:
    return GoalService(activity_log=AsyncMock(spec=LLCActivityLogService))


@pytest_asyncio.fixture
async def db():
    """A session over an in-memory database with the goals table: ancestry is judged from real rows."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    async with engine.begin() as conn:
        await conn.run_sync(LLCGoal.__table__.create)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
    await engine.dispose()


def _make_goal(
    company_id: str = "co1",
    title: str = "Test Goal",
    level: str = GoalLevel.VISION.value,
    parent_goal_id: uuid.UUID | None = None,
) -> LLCGoal:
    g = LLCGoal(
        company_id=company_id,
        title=title,
        level=level,
        status=GoalStatus.DRAFT.value,
        parent_goal_id=parent_goal_id,
    )
    g.id = uuid.uuid4()
    return g


# --------------------------------------------------------- GoalService CRUD


@pytest.mark.asyncio
async def test_create_goal(svc: GoalService) -> None:
    session = AsyncMock()
    session.flush = AsyncMock()

    with patch.object(svc, "_schedule_post_commit_index"):
        goal = await svc.create(
            session,
            company_id="co1",
            title="Vision 2030",
            level=GoalLevel.VISION,
        )

    assert goal.company_id == "co1"
    assert goal.title == "Vision 2030"
    assert goal.level == GoalLevel.VISION.value
    assert goal.status == GoalStatus.DRAFT.value
    assert goal.parent_goal_id is None
    session.add.assert_called_once_with(goal)
    session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_goal_with_parent(svc: GoalService) -> None:
    parent_id = uuid.uuid4()
    parent = _make_goal(level=GoalLevel.VISION.value)
    parent.id = parent_id
    session = AsyncMock()
    session.flush = AsyncMock()

    with patch.object(svc, "get", new=AsyncMock(return_value=parent)), patch.object(svc, "_schedule_post_commit_index"):
        goal = await svc.create(
            session,
            company_id="co1",
            title="Mission 1",
            level=GoalLevel.MISSION,
            parent_goal_id=parent_id,
        )

    assert goal.parent_goal_id == parent_id
    assert goal.level == GoalLevel.MISSION.value


@pytest.mark.asyncio
async def test_create_goal_invalid_level_hierarchy(svc: GoalService) -> None:
    """A KEY_RESULT child under a VISION parent must raise 422."""
    parent_id = uuid.uuid4()
    parent = _make_goal(level=GoalLevel.VISION.value)
    parent.id = parent_id
    session = AsyncMock()

    with patch.object(svc, "get", new=AsyncMock(return_value=parent)):
        with pytest.raises(HTTPException) as exc_info:
            await svc.create(
                session,
                company_id="co1",
                title="Bad KR",
                level=GoalLevel.KEY_RESULT,
                parent_goal_id=parent_id,
            )

    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_get_goal_not_found(svc: GoalService) -> None:
    session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=mock_result)

    result = await svc.get(session, uuid.uuid4())
    assert result is None


@pytest.mark.asyncio
async def test_get_goal_found(svc: GoalService) -> None:
    goal = _make_goal()
    session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = goal
    session.execute = AsyncMock(return_value=mock_result)

    result = await svc.get(session, goal.id)
    assert result is goal


@pytest.mark.asyncio
async def test_update_goal(svc: GoalService) -> None:
    goal = _make_goal(title="Old Title")
    session = AsyncMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()

    with patch.object(svc, "get", new=AsyncMock(return_value=goal)), patch.object(svc, "_schedule_post_commit_index"):
        updated = await svc.update(session, goal.id, title="New Title")

    assert updated is goal
    assert goal.title == "New Title"
    # #12322: `updated_at` is now populated inline by the UPDATE RETURNING
    # (Base's ``eager_defaults=True``), so the service no longer issues a
    # per-call ``session.refresh``. Freshness on a real engine is asserted by
    # ``test_update_goal_response_survives_sync_serialization`` below.
    session.refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_goal_not_found(svc: GoalService) -> None:
    session = AsyncMock()
    with patch.object(svc, "get", new=AsyncMock(return_value=None)):
        result = await svc.update(session, uuid.uuid4(), title="X")
    assert result is None


@pytest.mark.asyncio
async def test_update_goal_cross_tenant_parent_rejected(svc: GoalService) -> None:
    """Assigning a parent from a different company must raise HTTP 400."""
    goal = _make_goal(company_id="co1")
    parent = _make_goal(company_id="co2")  # different company
    new_parent_id = uuid.uuid4()
    parent.id = new_parent_id
    session = AsyncMock()

    async def _get(sess: object, gid: uuid.UUID) -> LLCGoal | None:
        if gid == goal.id:
            return goal
        if gid == new_parent_id:
            return parent
        return None

    with patch.object(svc, "get", new=_get):
        with pytest.raises(HTTPException) as exc_info:
            await svc.update(session, goal.id, parent_goal_id=new_parent_id)

    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_update_goal_invalid_level_hierarchy(svc: GoalService) -> None:
    """Changing level to skip a step must raise 422."""
    goal = _make_goal(level=GoalLevel.MISSION.value)
    parent_id = uuid.uuid4()
    parent = _make_goal(level=GoalLevel.VISION.value)
    parent.id = parent_id
    goal.parent_goal_id = parent_id
    session = AsyncMock()

    async def _get(sess: object, gid: uuid.UUID) -> LLCGoal | None:
        if gid == goal.id:
            return goal
        if gid == parent_id:
            return parent
        return None

    with patch.object(svc, "get", new=_get):
        with pytest.raises(HTTPException) as exc_info:
            # Trying to set level to KEY_RESULT while parent is VISION is invalid
            await svc.update(session, goal.id, level=GoalLevel.KEY_RESULT)

    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_update_goal_response_survives_sync_serialization() -> None:
    """GH#12209 regression: PATCH /llc/goals/{id} must not 500 with
    MissingGreenlet when the returned ORM object is synchronously serialized
    by ``GoalResponse.model_validate`` right after ``GoalService.update()``
    — the exact sequence in ``llc/api/goals.py::update_goal``.

    Uses a real in-memory SQLite (aiosqlite) AsyncSession rather than mocks
    so SQLAlchemy's actual attribute-expiry/RETURNING behavior on UPDATE is
    exercised: with Base's ``eager_defaults=True`` (#12322) the onupdate
    ``updated_at`` is fetched via RETURNING inline with the UPDATE, so it is
    fresh post-flush and the synchronous ``GoalResponse.model_validate`` never
    trips MissingGreenlet — without that setting this test would fail.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from llc.api.goals import GoalResponse
    from user_management.models.base import Base

    engine = create_async_engine("sqlite+aiosqlite://")  # canonical: ignore py-adhoc-db-engine (test-local)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[LLCGoal.__table__])

    session_factory = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        bind=engine, expire_on_commit=False, autoflush=False
    )  # canonical: ignore py-adhoc-db-engine (test-local)
    svc = GoalService(activity_log=AsyncMock(spec=LLCActivityLogService))

    async with session_factory() as session:
        with patch.object(svc, "_schedule_post_commit_index"):
            goal = await svc.create(session, company_id="co1", title="Vision", level=GoalLevel.VISION)
            await session.commit()
            goal_id = goal.id

    async with session_factory() as session:
        with patch.object(svc, "_schedule_post_commit_index"):
            updated = await svc.update(session, goal_id, status=GoalStatus.ACTIVE)
        await session.commit()

        # This is the exact call `update_goal` makes right after `svc.update()`
        # (llc/api/goals.py:180) — no MissingGreenlet, correct field values.
        response = GoalResponse.model_validate(updated)

    await engine.dispose()

    assert response.status == GoalStatus.ACTIVE.value
    assert response.updated_at is not None


@pytest.mark.asyncio
async def test_delete_goal_found(svc: GoalService) -> None:
    goal = _make_goal()
    session = AsyncMock()
    mock_result = MagicMock()
    mock_result.rowcount = 1
    session.execute = AsyncMock(return_value=mock_result)

    with (
        patch.object(svc, "get_subtree", new=AsyncMock(return_value=[goal])),
        patch.object(svc, "_schedule_post_commit_chromadb_delete"),
    ):
        deleted = await svc.delete(session, goal.id)

    assert deleted is True


@pytest.mark.asyncio
async def test_delete_goal_not_found(svc: GoalService) -> None:
    session = AsyncMock()

    with patch.object(svc, "get_subtree", new=AsyncMock(return_value=[])):
        deleted = await svc.delete(session, uuid.uuid4())

    assert deleted is False


@pytest.mark.asyncio
async def test_delete_goal_schedules_chromadb_cleanup(svc: GoalService) -> None:
    """Deleting a goal must schedule the ChromaDB cleanup of its own id."""
    root = _make_goal()

    session = AsyncMock()
    mock_result = MagicMock()
    mock_result.rowcount = 1
    session.execute = AsyncMock(return_value=mock_result)

    mock_schedule = MagicMock()
    with (
        patch.object(svc, "get_subtree", new=AsyncMock(return_value=[root])),
        patch.object(svc, "_schedule_post_commit_chromadb_delete", mock_schedule),
    ):
        deleted = await svc.delete(session, root.id)

    assert deleted is True
    mock_schedule.assert_called_once()
    _, call_kwargs = mock_schedule.call_args[0], mock_schedule.call_args
    ids_arg = call_kwargs[0][2]  # positional: session, company_id, ids
    assert ids_arg == [str(root.id)]


@pytest.mark.asyncio
async def test_delete_goal_with_goals_below_it_is_refused(svc: GoalService) -> None:
    """#12695: deleting it would delete every goal below it too, so nothing is deleted."""
    root = _make_goal()
    child = _make_goal(parent_goal_id=root.id)
    grandchild = _make_goal(parent_goal_id=child.id)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock())

    mock_schedule = MagicMock()
    with (
        patch.object(svc, "get_subtree", new=AsyncMock(return_value=[root, child, grandchild])),
        patch.object(svc, "_schedule_post_commit_chromadb_delete", mock_schedule),
        pytest.raises(HTTPException) as refused,
    ):
        await svc.delete(session, root.id)

    assert refused.value.status_code == 409
    assert refused.value.detail["contains"] == {"goals": 2}
    assert session.execute.await_count == 1  # the row lock; no DELETE was sent
    mock_schedule.assert_not_called()


# ------------------------------------------------------ Ancestry traversal


async def _stored_chain(db: AsyncSession, company_id: str = "co1") -> list[LLCGoal]:
    """A stored vision, mission and objective, each the parent of the next; root first."""
    vision = _make_goal(company_id, title="Vision", level=GoalLevel.VISION.value)
    mission = _make_goal(company_id, "Mission", GoalLevel.MISSION.value, parent_goal_id=vision.id)
    objective = _make_goal(company_id, "Objective", GoalLevel.OBJECTIVE.value, parent_goal_id=mission.id)
    for goal in (vision, mission, objective):
        db.add(goal)
        await db.flush()
    return [vision, mission, objective]


@pytest.mark.asyncio
async def test_get_ancestors_empty_for_root(svc: GoalService, db: AsyncSession) -> None:
    vision, _, _ = await _stored_chain(db)

    assert await svc.get_ancestors(db, vision.id, company_id="co1") == []


@pytest.mark.asyncio
async def test_get_ancestors_chain(svc: GoalService, db: AsyncSession) -> None:
    vision, mission, objective = await _stored_chain(db)

    ancestors = await svc.get_ancestors(db, objective.id, company_id="co1")

    assert [g.id for g in ancestors] == [vision.id, mission.id]


@pytest.mark.asyncio
async def test_get_subtree_single_node(svc: GoalService) -> None:
    root = _make_goal()
    session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=mock_result)

    with patch.object(svc, "get", new=AsyncMock(return_value=root)):
        subtree = await svc.get_subtree(session, root.id)

    assert len(subtree) == 1
    assert subtree[0] is root


@pytest.mark.asyncio
async def test_get_subtree_with_children(svc: GoalService) -> None:
    vision = _make_goal(title="Vision")
    mission1 = _make_goal(title="Mission 1")
    mission2 = _make_goal(title="Mission 2")
    mission1.parent_goal_id = vision.id
    mission2.parent_goal_id = vision.id

    call_count = 0

    async def _execute(stmt: object) -> MagicMock:
        nonlocal call_count
        result = MagicMock()
        if call_count == 0:
            result.scalars.return_value.all.return_value = [mission1, mission2]
        else:
            result.scalars.return_value.all.return_value = []
        call_count += 1
        return result

    session = AsyncMock()
    session.execute = _execute

    with patch.object(svc, "get", new=AsyncMock(return_value=vision)):
        subtree = await svc.get_subtree(session, vision.id)

    assert len(subtree) == 3


# ----------------------------------------------- get_goal_ancestry_for_work_item (GH#6469)


@pytest.mark.asyncio
async def test_get_goal_ancestry_for_work_item_not_found(svc: GoalService, db: AsyncSession) -> None:
    await _stored_chain(db)  # goals exist: the empty answer is about the id asked for

    assert await svc.get_goal_ancestry_for_work_item(db, uuid.uuid4(), company_id="co1") == []


@pytest.mark.asyncio
async def test_get_goal_ancestry_for_work_item_of_another_company(svc: GoalService, db: AsyncSession) -> None:
    _, _, objective = await _stored_chain(db)

    assert await svc.get_goal_ancestry_for_work_item(db, objective.id, company_id="co2") == []
    assert await svc.get_ancestors(db, objective.id, company_id="co2") == []


@pytest.mark.asyncio
async def test_get_goal_ancestry_for_work_item_root_goal(svc: GoalService, db: AsyncSession) -> None:
    vision, _, _ = await _stored_chain(db)

    result = await svc.get_goal_ancestry_for_work_item(db, vision.id, company_id="co1")

    assert [(n["id"], n["title"], n["level"]) for n in result] == [(str(vision.id), "Vision", GoalLevel.VISION.value)]


@pytest.mark.asyncio
async def test_get_goal_ancestry_for_work_item_chain(svc: GoalService, db: AsyncSession) -> None:
    _, _, objective = await _stored_chain(db)

    result = await svc.get_goal_ancestry_for_work_item(db, objective.id, company_id="co1")

    assert [n["title"] for n in result] == ["Vision", "Mission", "Objective"]


# ------------------------------------------------------- KB indexing


def _snapshot(goal: LLCGoal) -> dict:
    """The plain-value form ``_load_goal_snapshot`` returns for *goal* (#15612)."""
    return {
        "id": str(goal.id),
        "company_id": str(goal.company_id),
        "title": goal.title,
        "description": goal.description,
        "level": goal.level,
        "status": goal.status,
        "owner_agent_id": goal.owner_agent_id,
    }


@pytest.mark.asyncio
async def test_index_goal_upserts_to_chroma(svc: GoalService) -> None:
    import sys

    goal = _make_goal(company_id="co_test", title="Vision 2030")
    goal.description = "Long-term vision statement"

    mock_collection = AsyncMock()
    mock_client = AsyncMock()
    mock_client.get_or_create_collection = AsyncMock(return_value=mock_collection)
    mock_chroma_module = MagicMock()
    mock_chroma_module.get_async_chromadb_client = AsyncMock(return_value=mock_client)

    # utils.async_chromadb_client has a module-level NameError in the test env;
    # inject a mock module so the lazy `from ... import` inside _index_goal works.
    # #15612: _index_goal takes ids and reloads the row through its own session,
    # so the reload is stubbed here rather than a row being handed in.
    with (
        patch.dict(sys.modules, {"utils.async_chromadb_client": mock_chroma_module}),
        patch.object(svc, "_load_goal_snapshot", AsyncMock(return_value=_snapshot(goal))),
    ):
        await svc._index_goal(str(goal.id), "co_test")

    mock_collection.upsert.assert_awaited_once()
    call_kwargs = mock_collection.upsert.call_args
    assert call_kwargs.kwargs["ids"] == [str(goal.id)]
    assert "Vision 2030" in call_kwargs.kwargs["documents"][0]


@pytest.mark.asyncio
async def test_index_goal_skips_a_goal_that_no_longer_exists(svc: GoalService) -> None:
    """A goal deleted between commit and indexing is skipped, not guessed at (#15612)."""
    import sys

    mock_chroma_module = MagicMock()
    mock_chroma_module.get_async_chromadb_client = AsyncMock()

    with (
        patch.dict(sys.modules, {"utils.async_chromadb_client": mock_chroma_module}),
        patch.object(svc, "_load_goal_snapshot", AsyncMock(return_value=None)),
    ):
        await svc._index_goal(str(uuid.uuid4()), "co1")

    mock_chroma_module.get_async_chromadb_client.assert_not_awaited()


@pytest.mark.asyncio
async def test_index_goal_swallows_chroma_error(svc: GoalService) -> None:
    import sys

    goal = _make_goal()
    mock_chroma_module = MagicMock()
    mock_chroma_module.get_async_chromadb_client = AsyncMock(side_effect=RuntimeError("chroma down"))

    with (
        patch.dict(sys.modules, {"utils.async_chromadb_client": mock_chroma_module}),
        patch.object(svc, "_load_goal_snapshot", AsyncMock(return_value=_snapshot(goal))),
    ):
        await svc._index_goal(str(goal.id), goal.company_id)


@pytest.mark.asyncio
async def test_delete_from_chromadb_swallows_error(svc: GoalService) -> None:
    import sys

    mock_chroma_module = MagicMock()
    mock_chroma_module.get_async_chromadb_client = AsyncMock(side_effect=RuntimeError("chroma down"))

    with patch.dict(sys.modules, {"utils.async_chromadb_client": mock_chroma_module}):
        await svc._delete_from_chromadb("co1", ["id-1", "id-2"])
