# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Work item parent/child rules on create and update, on a real (SQLite) database (#18978).

Rows that already break the rules are seeded straight into the table, bypassing the service, the
way legacy data got there. They must be refused as a *new* parent target but never rewritten.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.agent_tools import LLCToolError, _create_task
from llc.models.enums import WorkItemType as T
from llc.models.sprint import LLCProject
from llc.models.work_item import LLCWorkItem
from llc.scheduler.liveness_monitor import LivenessMonitor
from llc.services.portability import PortabilityService
from llc.services.work_item_hierarchy import (
    ALLOWED_PARENT_TYPES,
    HierarchyViolation,
    ProjectRequired,
    count_items_without_project,
    find_hierarchy_violations,
    move_subtree_to_project,
    parent_if_allowed,
)
from llc.services.work_item_service import WorkItemService
from llc.tests import _e2e_harness as harness

pytestmark = pytest.mark.asyncio

MEMORY_URL = "sqlite+aiosqlite:///:memory:"
COMPANY = str(uuid.uuid4())
PROJECT = str(uuid.uuid4())


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    eng = create_async_engine(MEMORY_URL)  # canonical: ignore py-adhoc-db-engine (test-local engine)
    await harness.create_loop_schema(eng)
    factory = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
        eng, expire_on_commit=False, class_=AsyncSession
    )
    async with factory() as s:
        await _ensure_project(s, COMPANY, PROJECT)
        yield s
    await eng.dispose()


_DEFAULT = object()


async def _ensure_project(session, company, project) -> None:
    """The project row a work item names must exist in its company (#18978)."""
    if await session.get(LLCProject, uuid.UUID(project)) is None:
        session.add(LLCProject(id=uuid.UUID(project), company_id=uuid.UUID(company), name="P"))
        await session.flush()


async def _make(session, kind, *, parent=None, project=_DEFAULT, company=COMPANY, ensure=True):
    """Create through the service. Unless told otherwise: inherit from a parent, else sit in PROJECT."""
    if project is _DEFAULT:
        project = None if parent else PROJECT
    if project is not None and ensure:
        await _ensure_project(session, company, project)
    return await WorkItemService().create(
        session,
        company_id=company,
        type=kind,
        title=f"{kind.value}",
        parent_id=str(parent.id) if parent else None,
        project_id=project,
    )


async def _legacy(session, kind, *, parent_id=None, project_id=None, company=COMPANY):
    """A row written outside the service, as pre-rule data was."""
    row = LLCWorkItem(
        id=uuid.uuid4(),
        company_id=uuid.UUID(company),
        type=kind,
        title="legacy",
        labels=[],
        identifier=f"OLD-{uuid.uuid4().hex[:8]}",
        parent_id=parent_id,
        project_id=uuid.UUID(project_id) if project_id else None,
    )
    session.add(row)
    await session.flush()
    return row


_PARENT_FOR = {
    T.EPIC: [],
    T.FEATURE: [T.EPIC],
    T.PBI: [T.EPIC, T.FEATURE],
    T.TASK: [T.PBI],
    T.SPIKE: [T.PBI],
    T.RISK: [T.PBI],
    T.BUG: [T.PBI, T.EPIC],
    T.SUBTASK: [T.TASK, T.BUG],
}


def test_the_table_is_the_issue_table():
    assert {k: sorted(v, key=str) for k, v in ALLOWED_PARENT_TYPES.items()} == {
        k: sorted(v, key=str) for k, v in _PARENT_FOR.items()
    }


@pytest.mark.parametrize("child", list(T))
@pytest.mark.parametrize("parent_kind", list(T))
async def test_every_child_parent_pair(session, child, parent_kind):
    parent = (
        await _make(session, parent_kind, project=PROJECT)
        if parent_kind is T.EPIC
        else await _legacy(session, parent_kind, project_id=PROJECT)
    )
    if parent_kind in _PARENT_FOR[child]:
        item = await _make(session, child, parent=parent, project=PROJECT if child is T.EPIC else None)
        assert item.parent_id == parent.id
    else:
        with pytest.raises(HierarchyViolation):
            await _make(session, child, parent=parent)


@pytest.mark.parametrize("kind", list(T))
async def test_every_type_requires_a_project(session, kind):
    with pytest.raises(ProjectRequired, match="requires a project_id"):
        await _make(session, kind, project=None)


async def test_a_new_child_of_an_old_parent_with_no_project_must_name_one(session):
    old_pbi = await _legacy(session, T.PBI)  # from before the rule: no project
    with pytest.raises(ProjectRequired):
        await _make(session, T.TASK, parent=old_pbi)
    named = await _make(session, T.TASK, parent=old_pbi, project=PROJECT)
    assert str(named.project_id) == PROJECT


async def test_updating_an_old_item_with_no_project_works_when_project_and_parent_are_untouched(session):
    old = await _legacy(session, T.TASK)
    updated = await WorkItemService().update(session, str(old.id), title="renamed", priority="high", company_id=COMPANY)
    assert updated.title == "renamed" and updated.project_id is None


async def test_moving_an_old_item_with_no_project_under_a_project_less_parent_is_refused(session):
    """Touching the parent is a write that must leave the item in a project; update cannot name one."""
    old_pbi = await _legacy(session, T.PBI)
    old_task = await _legacy(session, T.TASK)
    with pytest.raises(ProjectRequired):
        await WorkItemService().update(session, str(old_task.id), parent_id=str(old_pbi.id), company_id=COMPANY)
    assert old_task.parent_id is None


async def test_moving_an_old_item_with_no_project_under_a_parent_with_one_gives_it_that_project(session):
    epic = await _make(session, T.EPIC)
    old_pbi = await _legacy(session, T.PBI)
    moved = await WorkItemService().update(session, str(old_pbi.id), parent_id=str(epic.id), company_id=COMPANY)
    assert str(moved.project_id) == PROJECT


async def test_items_without_a_project_are_counted_per_company(session):
    other = str(uuid.uuid4())
    await _legacy(session, T.TASK)
    await _legacy(session, T.PBI)
    await _legacy(session, T.TASK, company=other)
    await _legacy(session, T.TASK, project_id=PROJECT)
    assert await count_items_without_project(session) == {COMPANY: 2, other: 1}


async def test_parent_from_another_company_is_refused(session):
    foreign = await _make(session, T.EPIC, project=str(uuid.uuid4()), company=str(uuid.uuid4()))
    with pytest.raises(HierarchyViolation, match="not found in this company"):
        await _make(session, T.FEATURE, parent=foreign)


async def test_self_parent_is_refused(session):
    pbi = await _make(session, T.PBI)
    with pytest.raises(HierarchyViolation, match="own parent"):
        await WorkItemService().update(session, str(pbi.id), parent_id=str(pbi.id), company_id=COMPANY)


async def test_cycle_is_refused_and_the_walk_terminates(session):
    task = await _legacy(session, T.TASK)
    pbi = await _legacy(session, T.PBI, parent_id=task.id)  # legacy: a PBI under its own Task
    with pytest.raises(HierarchyViolation, match="cycle"):
        await WorkItemService().update(session, str(task.id), parent_id=str(pbi.id), company_id=COMPANY)


async def test_a_parent_chain_that_already_loops_is_refused_not_walked_forever(session):
    a = await _legacy(session, T.PBI)
    b = await _legacy(session, T.PBI, parent_id=a.id)
    a.parent_id = b.id
    await session.flush()
    with pytest.raises(HierarchyViolation, match="cyclic or deeper"):
        await _make(session, T.TASK, parent=a)


async def test_a_chain_through_another_company_is_refused_not_taken_for_its_end(session):
    """The loop closes behind the other company's row, where a walk inside the company cannot see it (#15989)."""
    task = await _legacy(session, T.TASK, project_id=PROJECT)
    foreign = await _legacy(session, T.PBI, parent_id=task.id, company=str(uuid.uuid4()))
    pbi = await _legacy(session, T.PBI, parent_id=foreign.id, project_id=PROJECT)
    with pytest.raises(HierarchyViolation, match="not found in this company"):
        await WorkItemService().update(session, str(task.id), parent_id=str(pbi.id), company_id=COMPANY)
    assert task.parent_id is None


async def test_child_inherits_the_parents_project(session):
    epic = await _make(session, T.EPIC, project=PROJECT)
    pbi = await _make(session, T.PBI, parent=epic)
    assert str(pbi.project_id) == PROJECT


async def test_child_cannot_name_a_different_project(session):
    epic = await _make(session, T.EPIC, project=PROJECT)
    with pytest.raises(HierarchyViolation, match="same project"):
        await _make(session, T.PBI, parent=epic, project=str(uuid.uuid4()))


async def test_reparenting_moves_the_whole_subtree(session):
    other = str(uuid.uuid4())
    epic_a = await _make(session, T.EPIC, project=PROJECT)
    epic_b = await _make(session, T.EPIC, project=other)
    pbi = await _make(session, T.PBI, parent=epic_a)
    task = await _make(session, T.TASK, parent=pbi)
    sub = await _make(session, T.SUBTASK, parent=task)
    await WorkItemService().update(session, str(pbi.id), parent_id=str(epic_b.id), company_id=COMPANY)
    for row in (pbi, task, sub):
        await session.refresh(row)
        assert str(row.project_id) == other
    assert pbi.parent_id == epic_b.id


async def test_update_that_leaves_parent_alone_works_on_an_invalid_row(session):
    epic_proj = str(uuid.uuid4())
    epic = await _make(session, T.EPIC, project=epic_proj)
    bad = await _legacy(session, T.TASK, parent_id=epic.id, project_id=PROJECT)  # wrong type, wrong project
    updated = await WorkItemService().update(session, str(bad.id), title="renamed", company_id=COMPANY)
    assert updated.title == "renamed"
    assert updated.parent_id == epic.id and str(updated.project_id) == PROJECT
    # passing the unchanged parent back (a form that resends every field) is also not a re-check
    await WorkItemService().update(session, str(bad.id), parent_id=str(epic.id), title="again", company_id=COMPANY)


async def test_the_read_only_report_names_invalid_rows_and_changes_nothing(session):
    epic = await _make(session, T.EPIC, project=PROJECT)
    bad = await _legacy(session, T.TASK, parent_id=epic.id, project_id=PROJECT)
    no_project = await _legacy(session, T.EPIC)
    rows, truncated = await find_hierarchy_violations(session, COMPANY)
    found = {v["id"]: v["reason"] for v in rows}
    assert truncated is False
    assert set(found) == {str(bad.id), str(no_project.id)}
    await session.refresh(bad)
    assert bad.parent_id == epic.id


async def _recovery_bug(session, stuck):
    """Run the liveness monitor's recovery path for *stuck* and return the Bug it created."""
    monitor = LivenessMonitor(poll_interval=9999)
    run = SimpleNamespace(id=uuid.uuid4())
    with patch.object(LivenessMonitor, "_resolve_manager", new=AsyncMock(return_value=None)):
        await monitor._create_recovery_item(session, run, stuck, COMPANY, str(uuid.uuid4()))
    rows = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.type == T.BUG))).scalars().all()
    assert len(rows) == 1
    return rows[0]


async def test_recovery_bug_follows_a_stuck_task_to_its_pbi(session):
    epic = await _make(session, T.EPIC, project=PROJECT)
    pbi = await _make(session, T.PBI, parent=epic)
    task = await _make(session, T.TASK, parent=pbi)
    bug = await _recovery_bug(session, task)
    assert bug.parent_id == pbi.id and str(bug.project_id) == PROJECT


async def test_recovery_bug_for_a_stuck_subtask_is_not_refused_and_keeps_the_project(session):
    """A Bug cannot sit under a Task, so the recovery item is unparented rather than lost."""
    epic = await _make(session, T.EPIC, project=PROJECT)
    pbi = await _make(session, T.PBI, parent=epic)
    task = await _make(session, T.TASK, parent=pbi)
    sub = await _make(session, T.SUBTASK, parent=task)
    bug = await _recovery_bug(session, sub)
    assert bug.parent_id is None and str(bug.project_id) == PROJECT


async def test_recovery_for_a_stuck_item_with_no_project_is_noted_on_the_item_not_lost(session):
    from llc.models.work_item import LLCWorkItemComment

    empty_company = str(uuid.uuid4())  # a company with no project at all
    old = await _legacy(session, T.TASK, company=empty_company)
    monitor = LivenessMonitor(poll_interval=9999)
    with patch.object(LivenessMonitor, "_resolve_manager", new=AsyncMock(return_value=None)):
        await monitor._create_recovery_item(
            session, SimpleNamespace(id=uuid.uuid4()), old, empty_company, str(uuid.uuid4())
        )
    bugs = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.type == T.BUG))).scalars().all()
    notes = (
        (await session.execute(select(LLCWorkItemComment).where(LLCWorkItemComment.work_item_id == old.id)))
        .scalars()
        .all()
    )
    assert bugs == [] and len(notes) == 1 and "Recovery" in notes[0].body


async def _unfiled_run_recovery(session):
    """Time out a run with no work item in a company with no project; return (publish mock, company)."""
    empty_company = str(uuid.uuid4())
    redis = AsyncMock()
    run = SimpleNamespace(id=uuid.uuid4())
    monitor = LivenessMonitor(poll_interval=9999)
    with (
        patch.object(LivenessMonitor, "_resolve_manager", new=AsyncMock(return_value=None)),
        patch("llc.scheduler.liveness_monitor.get_async_redis_client", new=AsyncMock(return_value=redis)),
    ):
        await monitor._create_recovery_item(session, run, None, empty_company, "agent-007")
    return redis.publish, empty_company, run


async def test_unfiled_recovery_with_no_work_item_notifies_the_company_once_without_user_ids(session):
    import json

    publish, company, run = await _unfiled_run_recovery(session)
    publish.assert_awaited_once()
    channel, raw = publish.await_args.args
    event = json.loads(raw)
    assert channel == "llc:agent:agent-007" and event["company_id"] == company
    assert event["event_type"] == "heartbeat_missed" and event["payload"]["reason"] == "recovery_unfiled"
    # the router addresses a company only (#20885): no user ids ride on the notice
    assert set(event["payload"]) == {"agent_id", "run_id", "reason", "message"}
    assert "agent-007" in event["payload"]["message"] and str(run.id) in event["payload"]["message"]


async def test_unfiled_recovery_with_no_work_item_creates_no_project_or_work_item(session):
    _, company, _ = await _unfiled_run_recovery(session)
    items = (await session.execute(select(LLCWorkItem).where(LLCWorkItem.company_id == uuid.UUID(company)))).scalars()
    projects = (await session.execute(select(LLCProject).where(LLCProject.company_id == uuid.UUID(company)))).scalars()
    assert items.all() == [] and projects.all() == []


async def test_agent_create_task_without_a_project_gets_an_error_it_can_act_on(session):
    with patch("llc.agent_tools._project_choices", new=AsyncMock(return_value=". Retry with a project_id from: P = 1")):
        with pytest.raises(LLCToolError, match="requires a project_id.*Retry with a project_id"):
            await _create_task(session, COMPANY, None, {"title": "write report"})
    made = await _create_task(session, COMPANY, None, {"title": "write report", "project_id": PROJECT})
    assert made["entity_type"] == "work_item"


async def test_agent_create_task_under_a_parent_inherits_its_project(session):
    pbi = await _make(session, T.PBI)
    made = await _create_task(session, COMPANY, None, {"title": "child", "parent_id": str(pbi.id)})
    row = await WorkItemService().get(session, made["entity_id"], company_id=COMPANY)
    assert str(row.project_id) == PROJECT and row.parent_id == pbi.id


async def test_template_seed_goes_through_the_rules_into_the_template_project(session):
    created, skipped, warnings = {"work_items": []}, {"work_items": []}, []
    template = {"work_items": [{"title": "Seed", "type": "epic", "is_seed": True, "project_id": "old-p"}]}
    svc = PortabilityService(session=session)
    await svc._import_seed_items(template, uuid.UUID(COMPANY), {"old-p": PROJECT}, created, skipped, warnings)
    row = await WorkItemService().get(session, created["work_items"][0], company_id=COMPANY)
    assert str(row.project_id) == PROJECT and row.type == T.EPIC and skipped["work_items"] == []


async def test_template_seed_with_no_project_to_land_in_is_reported_not_created(session):
    created, skipped, warnings = {"work_items": []}, {"work_items": []}, []
    template = {"work_items": [{"title": "Seed", "type": "epic", "is_seed": True}]}
    await PortabilityService(session=session)._import_seed_items(
        template, uuid.UUID(COMPANY), {}, created, skipped, warnings
    )
    assert created["work_items"] == [] and skipped["work_items"] == ["Seed"] and "no project" in warnings[0]


async def test_another_companys_project_is_refused_as_not_found(session):
    theirs = str(uuid.uuid4())
    await _ensure_project(session, str(uuid.uuid4()), theirs)
    with pytest.raises(HierarchyViolation, match=f"project {theirs} not found in this company"):
        await _make(session, T.PBI, project=theirs, ensure=False)


async def test_an_unknown_project_is_refused_with_the_same_message(session):
    unknown = str(uuid.uuid4())
    with pytest.raises(HierarchyViolation, match=f"project {unknown} not found in this company"):
        await _make(session, T.TASK, project=unknown, ensure=False)


async def test_a_parents_project_from_another_company_does_not_flow_to_the_child(session):
    """Legacy bad data: the parent sits in a foreign company's project. The child is refused, not seeded with it."""
    foreign = str(uuid.uuid4())
    await _ensure_project(session, str(uuid.uuid4()), foreign)
    bad_parent = await _legacy(session, T.PBI, project_id=foreign)
    with pytest.raises(HierarchyViolation, match="not found in this company"):
        await _make(session, T.TASK, parent=bad_parent)


async def test_recovery_for_a_stuck_item_with_no_project_falls_back_to_the_companys_oldest_project(session):
    from datetime import datetime, timezone

    older = str(uuid.uuid4())
    session.add(
        LLCProject(
            id=uuid.UUID(older), company_id=uuid.UUID(COMPANY), name="Older",
            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )
    )  # fmt: skip
    await session.flush()
    old = await _legacy(session, T.TASK)
    bug = await _recovery_bug(session, old)
    assert str(bug.project_id) == older


async def test_a_system_made_item_keeps_a_projectless_parent_when_it_brings_a_project(session):
    old_pbi = await _legacy(session, T.PBI)
    get = WorkItemService().get
    assert await parent_if_allowed(session, get, COMPANY, T.TASK, str(old_pbi.id), PROJECT) == str(old_pbi.id)
    assert await parent_if_allowed(session, get, COMPANY, T.TASK, str(old_pbi.id)) is None


async def test_a_project_id_is_compared_as_a_uuid_not_as_text(session):
    epic = await _make(session, T.EPIC, project=PROJECT)
    pbi = await _make(session, T.PBI, parent=epic, project=PROJECT.replace("-", ""))  # same project, other spelling
    assert str(pbi.project_id) == PROJECT


async def test_moving_a_subtree_reaches_every_depth_before_writing(session):
    root = await _legacy(session, T.EPIC, project_id=PROJECT)
    parent, chain = root, []
    for _ in range(40):  # deeper than the ancestor-walk limit
        parent = await _legacy(session, T.SUBTASK, parent_id=parent.id, project_id=PROJECT)
        chain.append(parent)
    other = uuid.uuid4()
    await _ensure_project(session, COMPANY, str(other))
    assert await move_subtree_to_project(session, root.id, other, uuid.UUID(COMPANY)) == 40
    for row in chain:
        await session.refresh(row)
        assert row.project_id == other


async def test_detaching_a_projectless_legacy_item_enforces_the_project_rule(session):
    epic = await _legacy(session, T.EPIC)
    pbi = await _legacy(session, T.PBI, parent_id=epic.id)  # legacy: neither has a project
    with pytest.raises(ProjectRequired):
        await WorkItemService().update(session, str(pbi.id), parent_id=None, company_id=COMPANY)
    await session.refresh(pbi)
    assert pbi.parent_id == epic.id


async def test_detaching_an_item_that_has_a_project_is_allowed_and_a_noop_detach_stays_a_noop(session):
    epic = await _make(session, T.EPIC, project=PROJECT)
    pbi = await _make(session, T.PBI, parent=epic)
    await WorkItemService().update(session, str(pbi.id), parent_id=None, company_id=COMPANY)
    await session.refresh(pbi)
    assert pbi.parent_id is None and str(pbi.project_id) == PROJECT
    legacy = await _legacy(session, T.EPIC)  # no parent, no project: nothing changes, so nothing is checked
    assert (
        await WorkItemService().update(session, str(legacy.id), title="x", parent_id=None, company_id=COMPANY)
    ).title == "x"


async def test_unfiled_recovery_with_no_work_item_lands_in_the_company_activity_feed(session):
    """Company users read the activity feed (it is pushed live to the dashboard); the router notice alone
    has no reader in the UI (#20930)."""
    from llc.models.activity import LLCActivityLog

    _, company, run = await _unfiled_run_recovery(session)
    rows = (
        (await session.execute(select(LLCActivityLog).where(LLCActivityLog.company_id == uuid.UUID(company))))
        .scalars()
        .all()
    )
    assert len(rows) == 1
    entry = rows[0]
    assert entry.action == "heartbeat.failed" and str(entry.entity_id) == str(run.id)
    assert entry.log_metadata["reason"] == "recovery_unfiled" and "agent-007" in entry.log_metadata["message"]


async def test_a_failed_unfiled_recovery_activity_write_does_not_fail_the_recovery(session):
    """The feed entry is best-effort: its failure is logged and the router notice still goes out."""
    redis = AsyncMock()
    run = SimpleNamespace(id=uuid.uuid4())
    with (
        patch.object(LivenessMonitor, "_resolve_manager", new=AsyncMock(return_value=None)),
        patch("llc.scheduler.liveness_monitor.get_async_redis_client", new=AsyncMock(return_value=redis)),
        patch("llc.scheduler.liveness_monitor.audit", new=AsyncMock(side_effect=RuntimeError("feed down"))),
        patch("llc.scheduler.liveness_monitor.logger") as log,
    ):
        await LivenessMonitor(poll_interval=9999)._create_recovery_item(
            session, run, None, str(uuid.uuid4()), "agent-007"
        )
    redis.publish.assert_awaited_once()
    assert any("not written" in c.args[0] for c in log.warning.call_args_list)
    assert log.warning.call_args.kwargs.get("exc_info") is True
