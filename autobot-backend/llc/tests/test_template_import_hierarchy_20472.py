# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A template import creates work items that meet the hierarchy rules (#20472), on a real (SQLite) database."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from autobot_shared.tool_catalogue import valid_approval_categories
from llc.models.enums import MembershipRole
from llc.models.enums import WorkItemType as T
from llc.models.membership import LLCCompanyMembership
from llc.models.sprint import LLCProject
from llc.models.work_item import LLCWorkItem
from llc.services.work_item_hierarchy import ALLOWED_PARENT_TYPES
from llc.services.work_item_import import (
    KIND_LIBRARY,
    build_restore_map,
    import_template_work,
    import_work_items,
    select_items,
)
from llc.tests import _e2e_harness as harness
from models.agent_org import AgentOrgNode

pytestmark = pytest.mark.asyncio

_BUILT_IN = {
    p.stem: json.loads(p.read_text(encoding="utf-8"))
    for p in sorted((Path(__file__).parent.parent / "built_in_templates").glob("*.json"))
}


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    await harness.create_loop_schema(eng)
    factory = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
        eng, expire_on_commit=False, class_=AsyncSession
    )
    async with factory() as s:
        yield s
    await eng.dispose()


async def _run(session, template) -> tuple[dict, dict, list]:
    created = {"projects": [], "work_items": []}
    skipped = {"work_items": []}
    template = {"export_kind": KIND_LIBRARY, **template}  # tests state their kind; a stated one wins
    skipped_items = await import_template_work(session, template, uuid.uuid4(), created, skipped, [])
    return created, skipped, skipped_items


async def _rows(session) -> dict:
    return {r.title: r for r in (await session.execute(select(LLCWorkItem))).scalars()}


def _item(source_id, title, type_, parent=None, project="p1") -> dict:
    return {"id": source_id, "title": title, "type": type_, "parent_id": parent, "project_id": project}


@pytest.mark.parametrize("template", _BUILT_IN.values(), ids=_BUILT_IN.keys())
async def test_a_built_in_template_imports_every_item_as_an_epic_in_a_project_named_after_it(session, template) -> None:
    created, skipped, skipped_items = await _run(session, template)
    assert (len(created["work_items"]), skipped["work_items"], skipped_items) == (3, [], [])
    assert len(created["projects"]) == 1
    project = await session.get(LLCProject, uuid.UUID(created["projects"][0]))
    assert project.name == template["metadata"]["name"]
    rows = list((await _rows(session)).values())
    assert len(rows) == 3
    for row in rows:
        assert row.type == T.EPIC and row.project_id == project.id
        assert not ALLOWED_PARENT_TYPES[T.EPIC] and row.parent_id is None


async def test_a_snapshot_chain_keeps_its_parents_whatever_order_it_lists_them(session) -> None:
    template = {
        "export_kind": "snapshot",
        "projects": [{"id": "p1", "name": "P"}],
        "work_items": [
            _item("pbi", "PBI", "pbi", parent="feat"),
            _item("feat", "Feature", "feature", parent="epic"),
            _item("epic", "Epic", "epic"),
        ],
    }
    created, _, skipped_items = await _run(session, template)
    rows = await _rows(session)
    assert skipped_items == [] and len(created["work_items"]) == 3
    assert rows["PBI"].parent_id == rows["Feature"].id
    assert rows["Feature"].parent_id == rows["Epic"].id
    assert rows["PBI"].project_id == rows["Epic"].project_id


async def test_an_item_whose_parent_is_missing_is_reported_and_not_created(session) -> None:
    template = {
        "projects": [{"id": "p1", "name": "P"}],
        "work_items": [_item("f", "Orphan", "feature", parent="gone"), _item("t", "Child", "pbi", parent="f")],
    }
    created, skipped, skipped_items = await _run(session, template)
    assert created["work_items"] == [] and await _rows(session) == {}
    assert [(s["title"], s["reason"]) for s in skipped_items] == [
        ("Orphan", "parent_missing"),
        ("Child", "parent_not_imported"),
    ]
    assert skipped["work_items"] == ["Orphan", "Child"]


async def test_a_hierarchy_violation_is_reported_not_raised(session) -> None:
    template = {
        "projects": [{"id": "p1", "name": "P"}],
        "work_items": [_item("e", "Epic", "epic"), _item("t", "Task", "task", parent="e")],
    }
    created, _, skipped_items = await _run(session, template)
    assert len(created["work_items"]) == 1
    assert [(s["title"], s["reason"]) for s in skipped_items] == [("Task", "hierarchy_violation")]


async def test_a_template_export_still_imports_only_its_seeds(session) -> None:
    template = {
        "export_kind": "template",
        "projects": [{"id": "p1", "name": "P"}],
        "seed_work_items": [{**_item("e", "Seed", "epic"), "is_seed": True}],
        "work_items": [_item("x", "Not a seed", "epic")],
    }
    created, _, _ = await _run(session, template)
    assert list(await _rows(session)) == ["Seed"] and len(created["work_items"]) == 1


async def test_a_two_item_loop_and_a_self_parent_are_reported_as_cycles(session) -> None:
    template = {
        "projects": [{"id": "p1", "name": "P"}],
        "work_items": [
            _item("a", "A", "feature", parent="b"),
            _item("b", "B", "feature", parent="a"),
            _item("s", "Self", "feature", parent="s"),
            _item("ok", "Fine", "epic"),
        ],
    }
    created, _, skipped_items = await _run(session, template)
    assert sorted((s["title"], s["reason"]) for s in skipped_items) == [
        ("A", "parent_cycle"),
        ("B", "parent_cycle"),
        ("Self", "parent_cycle"),
    ]
    assert list(await _rows(session)) == ["Fine"] and len(created["work_items"]) == 1


async def test_an_item_naming_a_project_that_was_not_imported_is_skipped_not_moved(session) -> None:
    template = {"projects": [{"id": "p1", "name": "P"}], "work_items": [_item("e", "Lost", "epic", project="nope")]}
    _, _, skipped_items = await _run(session, template)
    assert [(s["title"], s["reason"]) for s in skipped_items] == [("Lost", "project_not_imported")]
    assert await _rows(session) == {}


async def test_an_item_with_no_project_to_go_to_is_reported(session) -> None:
    created, skipped, skipped_items = await _run(session, {"work_items": []})
    assert (created["projects"], skipped_items) == ([], [])
    report = await import_work_items([_item("e", "Homeless", "epic", project=None)], uuid.uuid4(), {}, _never)
    assert [(s["title"], s["reason"]) for s in report["skipped_items"]] == [("Homeless", "no_project")]
    assert report["created"] == [] and report["warnings"]


async def _never(*_args):  # noqa: ANN002, ANN202
    raise AssertionError("an item with no project must not be created")


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (None, ["seed"]),
        ("not-a-kind", ["seed"]),
        ("template", ["seed"]),
        ("snapshot", ["seed", "plain"]),
        ("library", ["seed", "plain"]),
    ],
)
async def test_select_items_reads_a_missing_or_unknown_kind_as_a_template_export(kind, expected) -> None:
    template = {
        "seed_work_items": [{"title": "seed", "is_seed": True}],
        "work_items": [{"title": "plain"}],
    }
    if kind:
        template["export_kind"] = kind
    assert [i["title"] for i in select_items(template)] == expected


# --- restoring status and assignees, and the no-project fallback (#21345) -------------------------------------


def _restore(agents=None, users=()) -> dict:
    return {"agents": agents or {}, "users": set(users)}


async def _recorded(items, restore, project_ids=None) -> tuple[list, dict]:
    seen = []

    async def _make(item, _company, _project, _parent):  # noqa: ANN001, ANN202
        seen.append(item)
        return uuid.uuid4()

    report = await import_work_items(items, uuid.uuid4(), project_ids or {"p1": "proj"}, _make, restore)
    return seen, report


async def test_status_and_assignees_are_carried_and_the_agent_is_remapped() -> None:
    user = str(uuid.uuid4())
    item = {**_item("a", "Task", "epic"), "status": "in_progress", "assignee_agent_id": "old-node"}
    other = {**_item("b", "Mine", "epic"), "assignee_user_id": user}
    seen, report = await _recorded([item, other], _restore({"old-node": "new-node"}, [user]))
    assert [(i["status"], i["assignee_agent_id"]) for i in seen[:1]] == [("in_progress", "new-node")]
    assert seen[1]["assignee_user_id"] == user
    assert len(report["created"]) == 2 and report["skipped_items"] == []


async def test_a_value_that_cannot_be_restored_is_reported_with_its_reason_and_the_item_is_still_created() -> None:
    item = {
        **_item("a", "Task", "epic"),
        "status": "archived",
        "assignee_agent_id": "gone",
        "assignee_user_id": str(uuid.uuid4()),
    }
    seen, report = await _recorded([item], _restore())
    assert len(report["created"]) == 1 and report["skipped_titles"] == []
    assert not {"status", "assignee_agent_id", "assignee_user_id"} & set(seen[0])
    assert [(s["field"], s["reason"]) for s in report["skipped_items"]] == [
        ("status", "status_invalid"),
        ("assignee_agent_id", "assignee_agent_not_imported"),
        ("assignee_user_id", "assignee_user_not_member"),
    ]
    assert len(report["warnings"]) == 3


async def test_a_snapshot_item_without_status_or_assignees_imports_as_before() -> None:
    seen, report = await _recorded([_item("a", "Plain", "epic")], None)
    assert seen[0].get("status") is None and not seen[0].get("assignee_agent_id")
    assert len(report["created"]) == 1 and report["skipped_items"] == []


async def test_a_restored_status_lands_on_the_row(session) -> None:
    done = {**_item("a", "Done", "epic"), "status": "done"}
    template = {"projects": [{"id": "p1", "name": "P"}], "work_items": [done]}
    _, _, skipped_items = await _run(session, template)
    assert skipped_items == [] and (await _rows(session))["Done"].status == "done"


async def test_an_item_naming_a_project_in_a_template_without_projects_lands_in_the_fallback(session) -> None:
    template = {"work_items": [_item("e", "Named", "epic", project="source-project")]}
    created, _, skipped_items = await _run(session, template)
    assert skipped_items == [] and len(created["projects"]) == 1 and len(created["work_items"]) == 1
    assert (await _rows(session))["Named"].project_id == uuid.UUID(created["projects"][0])


_EXPORTED = "2026-03-04T05:06:07+00:00"
_EXPORTED_AT = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc)


def _stamped(row, name):  # noqa: ANN001, ANN202
    """The column as an aware UTC datetime (SQLite hands it back naive)."""
    value = getattr(row, name)
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


async def _import_one(session, status, **times) -> LLCWorkItem:  # noqa: ANN003
    item = {**_item("a", "Item", "epic"), "status": status, **times}
    await _run(session, {"projects": [{"id": "p1", "name": "P"}], "work_items": [item]})
    return (await _rows(session))["Item"]


@pytest.mark.parametrize(
    ("status", "name"), [("done", "completed_at"), ("in_progress", "started_at"), ("cancelled", "cancelled_at")]
)
async def test_a_restored_status_keeps_its_exported_timestamp(session, status, name) -> None:
    row = await _import_one(session, status, **{name: _EXPORTED})
    assert _stamped(row, name) == _EXPORTED_AT


@pytest.mark.parametrize(
    ("status", "name"), [("done", "completed_at"), ("in_progress", "started_at"), ("cancelled", "cancelled_at")]
)
async def test_a_restored_status_without_an_exported_timestamp_is_stamped_at_import(session, status, name) -> None:
    before = datetime.now(timezone.utc)
    row = await _import_one(session, status)
    stamp = _stamped(row, name)
    assert stamp is not None and before <= stamp <= datetime.now(timezone.utc)
    others = {"completed_at", "started_at", "cancelled_at"} - {name}
    assert all(getattr(row, other) is None for other in others)


async def test_an_unparseable_exported_timestamp_is_reported_and_the_item_is_stamped_instead(session) -> None:
    template = {
        "projects": [{"id": "p1", "name": "P"}],
        "work_items": [{**_item("a", "Item", "epic"), "status": "done", "completed_at": "yesterday"}],
    }
    _, _, skipped_items = await _run(session, template)
    assert [(s["field"], s["reason"]) for s in skipped_items] == [("completed_at", "timestamp_invalid")]
    assert _stamped((await _rows(session))["Item"], "completed_at") is not None


async def test_build_restore_map_maps_agent_nodes_and_keeps_only_member_users(session) -> None:
    company, member, outsider = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    node = uuid.uuid4()
    session.add(AgentOrgNode(id=node, agent_id="landed-slug", name="A", company_id=company))
    session.add(
        LLCCompanyMembership(
            id=uuid.uuid4(),
            company_id=company,
            user_id=member,
            role=MembershipRole.MEMBER,
            created_at=datetime.now(timezone.utc),
        )
    )
    await session.flush()
    template = {
        "export_kind": KIND_LIBRARY,
        "agents": [{"agent_id": "src", "node_id": "old-node"}, {"agent_id": "skipped", "node_id": "other-node"}],
        "work_items": [{"assignee_user_id": str(member)}, {"assignee_user_id": str(outsider)}],
    }
    restore = await build_restore_map(session, template, company, {"src": "landed-slug"})
    assert restore == {"agents": {"old-node": str(node)}, "users": {str(member)}}


async def test_an_assignee_user_who_is_not_a_member_and_an_agent_not_landed_are_skipped_in_the_db(session) -> None:
    company, outsider = uuid.uuid4(), uuid.uuid4()
    session.add(AgentOrgNode(id=uuid.uuid4(), agent_id="landed-slug", name="A", company_id=company))
    await session.flush()
    template = {
        "export_kind": KIND_LIBRARY,
        "projects": [{"id": "p1", "name": "P"}],
        "agents": [{"agent_id": "src", "node_id": "old-node"}],
        "work_items": [
            {**_item("a", "Mine", "epic"), "assignee_user_id": str(outsider), "assignee_agent_id": str(uuid.uuid4())}
        ],
    }
    created = {"projects": [], "work_items": []}
    skipped_items = await import_template_work(
        session, template, company, created, {"work_items": []}, [], landed_agents={"src": "landed-slug"}
    )
    assert sorted(s["reason"] for s in skipped_items) == ["assignee_agent_not_imported", "assignee_user_not_member"]
    row = (await _rows(session))["Mine"]
    assert row.assignee_user_id is None and row.assignee_agent_id is None


async def test_an_omitted_project_child_is_created_in_its_landed_parents_project(session) -> None:
    """#21356: the first-project fallback would put it in p1 and the hierarchy rule would reject it."""
    template = {
        "projects": [{"id": "p1", "name": "First"}, {"id": "p2", "name": "Second"}],
        "work_items": [
            _item("epic", "Epic", "epic", project="p2"),
            _item("feat", "Feature", "feature", parent="epic", project=None),
        ],
    }
    created, _, skipped_items = await _run(session, template)
    rows = await _rows(session)
    assert skipped_items == [] and len(created["work_items"]) == 2
    assert rows["Feature"].project_id == rows["Epic"].project_id


async def test_requires_approval_before_valid_categories_survive_import(session) -> None:
    """#21356: a hand-authored item's valid categories are stored on the created row."""
    valid = sorted(valid_approval_categories())[0]
    gated = {**_item("a", "Gated", "epic"), "requires_approval_before": [valid]}
    _, _, skipped_items = await _run(session, {"projects": [{"id": "p1", "name": "P"}], "work_items": [gated]})
    assert skipped_items == []
    assert (await _rows(session))["Gated"].requires_approval_before == [valid]


async def test_an_item_with_an_unknown_approval_category_is_skipped_with_its_children(session) -> None:
    """#21356: fail closed. One unknown category skips the whole item (never created with a weaker gate)."""
    valid = sorted(valid_approval_categories())[0]
    gated = {**_item("a", "Gated", "epic"), "requires_approval_before": [valid, "not-a-category"]}
    only_unknown = {**_item("c", "OnlyUnknown", "epic"), "requires_approval_before": ["not-a-category"]}
    child = _item("b", "Child", "feature", parent="a")
    template = {"projects": [{"id": "p1", "name": "P"}], "work_items": [gated, only_unknown, child]}
    _, skipped, skipped_items = await _run(session, template)
    assert await _rows(session) == {}
    assert {(s["title"], s["reason"]) for s in skipped_items} == {
        ("Gated", "approval_category_unknown"),
        ("OnlyUnknown", "approval_category_unknown"),
        ("Child", "parent_not_imported"),
    }
    assert sorted(skipped["work_items"]) == ["Child", "Gated", "OnlyUnknown"]


@pytest.mark.parametrize("bad", [{"x": 1}, ["nested"], None, 7])
async def test_a_non_string_approval_category_is_rejected_without_raising(session, bad) -> None:
    """#21356: a hand-authored non-string category is an unknown one, never a TypeError that aborts the import."""
    valid = sorted(valid_approval_categories())[0]
    odd = {**_item("a", "Odd", "epic"), "requires_approval_before": [valid, bad]}
    clean = _item("b", "Clean", "epic")
    _, _, skipped_items = await _run(session, {"projects": [{"id": "p1", "name": "P"}], "work_items": [odd, clean]})
    assert set(await _rows(session)) == {"Clean"}
    assert [(s["title"], s["reason"]) for s in skipped_items] == [("Odd", "approval_category_unknown")]


async def test_a_member_user_id_in_another_uuid_spelling_is_kept(session) -> None:
    """A member id written upper-case or without hyphens still matches; the stored id is the canonical text."""
    member = uuid.uuid4()
    for spelling in (str(member).upper(), member.hex):
        seen, report = await _recorded(
            [{**_item("a", "Item", "epic"), "assignee_user_id": spelling}], _restore(users=[str(member)])
        )
        assert seen[0]["assignee_user_id"] == str(member)
        assert report["skipped_items"] == []


async def test_an_item_naming_an_agent_and_a_user_keeps_only_the_user_and_reports_the_agent() -> None:
    member = str(uuid.uuid4())
    item = {**_item("a", "Item", "epic"), "assignee_agent_id": "node", "assignee_user_id": member}
    seen, report = await _recorded([item], _restore(agents={"node": "new-node"}, users=[member]))
    assert seen[0]["assignee_user_id"] == member and "assignee_agent_id" not in seen[0]
    assert [(s["field"], s["reason"]) for s in report["skipped_items"]] == [("assignee_agent_id", "assignee_conflict")]
