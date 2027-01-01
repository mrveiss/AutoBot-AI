# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A company export carries what the import reads, so a round trip keeps the org chart (#14834).

The agent export named ``llc_agent_status``, a column no migration creates, and left out
``reports_to``, ``org_role``, ``title`` and ``capabilities``. Work items were exported without
``labels`` and ``requires_approval_before``, which the import reads too. The import ignored
``status``, so a paused or terminated agent would have arrived ``available``.

SQLite harness (``test_llc_org_chart``): the tables come from the real models, the export
collectors and ``execute_import`` are the real ones, and the assertions read persisted rows.
``_import_agent``'s INSERT and the reporting-line UPDATE are PostgreSQL text, so :func:`_on_sqlite`
writes exactly the values they bind.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa
from sqlalchemy.sql.elements import TextClause

from autobot_shared.tool_catalogue import valid_approval_categories
from llc.models.enums import WorkItemType
from llc.models.work_item import LLCWorkItem
from llc.services.controls_service import ControlsService
from llc.services.portability import PortabilityService
from llc.services.portability_import import imported_lifecycle
from llc.services.work_item_service import WorkItemService
from llc.tests import _e2e_harness as harness
from llc.tests import test_llc_org_chart as _org_chart_harness
from models.agent_org import AgentOrgNode

# The SQLite harness fixtures, re-exported so pytest finds them in this module.
engine = _org_chart_harness.engine
session_factory = _org_chart_harness.session_factory

_CHART = ("org_role", "title", "capabilities")
_LIFECYCLE = ("status", "pause_reason", "paused_at", "pre_pause_status", "heartbeat_enabled")
_BEATING = {"heartbeat_enabled": True, "heartbeat_cron": "* * * * *"}
_STOPPED_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _on_sqlite(session):  # noqa: ANN001, ANN202
    """Run the import's two PostgreSQL text statements against the harness tables."""
    real = session.execute

    async def execute(statement, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if isinstance(statement, TextClause):
            params = dict(statement.compile().params)
            if "INSERT INTO agent_org_nodes" in statement.text:
                params["adapter_config"] = json.loads(params["adapter_config"])
                session.add(AgentOrgNode(**params))
                return await session.flush()
            if "UPDATE agent_org_nodes SET reports_to" in statement.text:
                statement = statement.bindparams(cid=params["cid"].hex)
        return await real(statement, *args, **kwargs)

    return patch.object(session, "execute", execute)


def _node(company: uuid.UUID, slug: str, **columns: Any) -> AgentOrgNode:
    return AgentOrgNode(id=uuid.uuid4(), agent_id=slug, name=slug, company_id=company, **columns)


async def _seed_source(session_factory) -> uuid.UUID:  # noqa: ANN001
    """A lead, a report, a paused and a terminated agent, and one work item with a label and a gate."""
    company = uuid.uuid4()
    async with session_factory() as session:
        session.add(_node(company, "lead", org_role="coordinator", title="Head", capabilities='["plan"]'))
        session.add(
            _node(company, "report", reports_to="lead", org_role="specialist", title="Dev", capabilities='["code"]')
        )
        stop = {"pause_reason": "board", "paused_at": _STOPPED_AT, **_BEATING}
        session.add(_node(company, "held", status="paused", pre_pause_status="on_leave", **stop))
        session.add(_node(company, "gone", status="terminated", **stop))
        await WorkItemService().create(
            session,
            str(company),
            WorkItemType.EPIC,
            "Gated",
            project_id=await harness.seed_project(session, company),
            labels=["keep-me"],
            requires_approval_before=sorted(valid_approval_categories())[:1],
            wake_agents=False,
        )
        await session.commit()
    return company


async def _export(session_factory, company: uuid.UUID) -> Dict[str, Any]:  # noqa: ANN001
    """The agents and work items of a snapshot, through the real collectors and JSON."""
    async with session_factory() as session:
        svc = PortabilityService(session)
        payload = {
            "schema_version": "1.0",
            "export_kind": "snapshot",
            "company": {"id": str(company), "name": "Copy", "slug": f"copy-{uuid.uuid4().hex[:8]}"},
            "agents": await svc._export_agents(str(company), {}),
            "work_items": await svc._export_all_work_items(company),
        }
    return json.loads(json.dumps(payload))


async def _import(session_factory, template: Dict[str, Any]) -> Dict[str, Any]:  # noqa: ANN001
    async with session_factory() as session:
        with _on_sqlite(session), patch.object(PortabilityService, "_agent_names_exist", AsyncMock(return_value=[])):
            result = await PortabilityService(session).execute_import(template)
        await session.commit()
    return result


async def _round_trip(session_factory):  # noqa: ANN001, ANN202
    """(source company, copy company, import result)."""
    source = await _seed_source(session_factory)
    result = await _import(session_factory, await _export(session_factory, source))
    return source, uuid.UUID(result["company_id"]), result


async def _agents(session_factory, company: uuid.UUID) -> Dict[str, AgentOrgNode]:  # noqa: ANN001
    async with session_factory() as session:
        stmt = sa.select(AgentOrgNode).where(AgentOrgNode.company_id == company)
        return {n.name: n for n in (await session.execute(stmt)).scalars()}


@pytest.mark.asyncio
async def test_a_two_level_hierarchy_survives_export_and_import(session_factory):  # noqa: ANN001
    source, copy, result = await _round_trip(session_factory)

    before, after = await _agents(session_factory, source), await _agents(session_factory, copy)
    assert after["report"].reports_to == after["lead"].agent_id
    assert after["lead"].reports_to is None and result["dropped_reporting_lines"] == []
    for name in ("lead", "report"):
        assert [getattr(after[name], c) for c in _CHART] == [getattr(before[name], c) for c in _CHART]


@pytest.mark.asyncio
async def test_labels_and_approval_gates_survive_export_and_import(session_factory):  # noqa: ANN001
    source, copy, _ = await _round_trip(session_factory)

    async with session_factory() as session:
        rows = (await session.execute(sa.select(LLCWorkItem))).scalars().all()
    items = {row.company_id: row for row in rows}
    assert items[copy].labels == ["keep-me"]
    assert items[copy].requires_approval_before == items[source].requires_approval_before != []


@pytest.mark.asyncio
async def test_paused_and_terminated_agents_stay_stopped(session_factory):  # noqa: ANN001
    source, copy, _ = await _round_trip(session_factory)

    before, after = await _agents(session_factory, source), await _agents(session_factory, copy)
    assert [getattr(after["held"], c) for c in _LIFECYCLE] == [getattr(before["held"], c) for c in _LIFECYCLE]
    assert after["gone"].status == "terminated" and after["gone"].heartbeat_enabled is False
    assert after["gone"].pause_reason == "board" and after["gone"].paused_at == before["gone"].paused_at


@pytest.mark.asyncio
async def test_an_imported_paused_agent_resumes_to_what_it_was(session_factory):  # noqa: ANN001
    _, copy, _ = await _round_trip(session_factory)
    slug = (await _agents(session_factory, copy))["held"].agent_id

    async with session_factory() as session:
        with patch("llc.services.controls_service.get_async_redis_client", AsyncMock(return_value=None)):
            # The control's text SQL compares the id as the harness stores it.
            await ControlsService(activity_log=AsyncMock()).resume_agent(session, copy.hex, slug, "user")
        await session.commit()

    resumed = (await _agents(session_factory, copy))["held"]
    assert (resumed.status, resumed.heartbeat_enabled, resumed.pause_reason) == ("on_leave", True, None)


@pytest.mark.asyncio
async def test_a_file_without_status_still_imports_as_available(session_factory):  # noqa: ANN001
    """Compatibility guard for older export files; the defaults it checks predate the fix."""
    template = await _export(session_factory, await _seed_source(session_factory))
    for agent in template["agents"]:
        for key in ("status", "pause_reason", "paused_at", "pre_pause_status"):
            del agent[key]

    copy = uuid.UUID((await _import(session_factory, template))["company_id"])

    held = (await _agents(session_factory, copy))["held"]
    assert (held.status, held.heartbeat_enabled, held.pause_reason) == ("available", True, None)


@pytest.mark.parametrize(
    "given, status, beats",
    [
        ("assigned", "available", True),
        ("in_sprint", "available", True),
        ("no-such-status", "available", True),
        ("on_leave", "on_leave", True),
        ("inactive", "inactive", False),
        ("terminated", "terminated", False),
    ],
)
def test_the_status_an_import_may_set(given, status, beats):
    columns = imported_lifecycle({"status": given, "heartbeat_enabled": True, "pre_pause_status": "available"})

    assert (columns["status"], columns["heartbeat_enabled"], columns["pre_pause_status"]) == (status, beats, None)


_NESTED = {
    "env": {"API_KEY": "sk-live-x", "REGION": "north"},  # pragma: allowlist secret
    "chain": [{"password": "pw-live-x"}],  # pragma: allowlist secret
}
_SCRUBBED = {
    "env": {"API_KEY": "{{API_KEY}}", "REGION": "north"},  # pragma: allowlist secret
    "chain": [{"password": "{{PASSWORD}}"}],  # pragma: allowlist secret
}


@pytest.mark.asyncio
async def test_a_secret_nested_in_adapter_config_is_not_exported(session_factory):  # noqa: ANN001
    company = uuid.uuid4()
    async with session_factory() as session:
        session.add(_node(company, "nested", adapter_config=_NESTED))
        await session.commit()
        [agent] = await PortabilityService(session)._export_agents(str(company), {})

    assert agent["adapter_config"] == _SCRUBBED


@pytest.mark.asyncio
async def test_routine_and_project_env_are_scrubbed():
    routine = SimpleNamespace(
        id=uuid.uuid4(), name="r", description=None, cron_schedule="* * * * *", assignee_agent_id=None,
        produces="new_work_item", work_item_template=None, env=_NESTED,
    )  # fmt: skip
    project = SimpleNamespace(
        id=uuid.uuid4(), name="p", description=None, status="backlog", program_id=None, goal_id=None,
        target_date=None, env=_NESTED, auto_rollover=False,
    )  # fmt: skip
    svc = PortabilityService(AsyncMock())

    svc.session.execute = AsyncMock(return_value=[(routine,)])
    [exported_routine] = await svc._export_routines("company", {})
    svc.session.execute = AsyncMock(side_effect=[[], [(project,)]])
    [exported_project], _ = await svc._export_projects_portfolios("company", {})

    assert exported_routine["env"] == _SCRUBBED and exported_project["env"] == _SCRUBBED
