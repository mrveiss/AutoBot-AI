# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Company OS mutators write their activity row, naming the acting user (#20101).

Each test builds the service the way the routes do (no log injected) against a real in-memory
database and reads the row back. A failed audit write must fail the operation and leave nothing
behind, so each service also has a test whose log refuses the write.
"""

from __future__ import annotations

import uuid
from typing import Optional
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from llc.models.activity import LLCActivityLog
from llc.models.company_os import LLCProcess, LLCRoleSkill
from llc.models.enums import ActivityEventType
from llc.services.actor import ActivityRecordError
from llc.services.company_os.graph_types import GraphSpec
from llc.services.company_os.graphs import GraphService
from llc.services.company_os.processes import ProcessService
from llc.services.company_os.role_skills import RoleSkillService
from llc.services.company_os.workflows import CompanyOsWorkflowService
from llc.tests.test_company_os_api import ADMIN_A, COMPANY_A, GRAPH, _role, factory  # noqa: F401
from models.workflow import Workflow


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):  # noqa: ANN001, ANN202
    """No Redis: the pub/sub fan-out is best-effort and is not what these tests are about."""
    monkeypatch.setattr("llc.services.activity_log.get_async_redis_client", AsyncMock(return_value=None))
    with patch("live_event_manager.publish_live_event", AsyncMock()):
        yield


def _refusing(service) -> None:  # noqa: ANN001
    service.activity_log.record = AsyncMock(side_effect=RuntimeError("audit store down"))


async def _actions(maker: async_sessionmaker[AsyncSession]) -> list[LLCActivityLog]:
    async with maker() as s:
        rows = await s.execute(sa.select(LLCActivityLog).order_by(LLCActivityLog.occurred_at))
        return list(rows.scalars())


async def _process(s: AsyncSession, role: uuid.UUID, svc: Optional[ProcessService] = None) -> LLCProcess:
    return await (svc or ProcessService()).create(
        s, COMPANY_A, process_key="p1", name="Qualify", owner_role_id=role, actor=ADMIN_A, required_skills=["sql"]
    )


async def _workflow(s: AsyncSession, role: uuid.UUID, wid: str = "wf") -> Workflow:
    return await CompanyOsWorkflowService().create(s, COMPANY_A, workflow_id=wid, actor=ADMIN_A, owner_role_id=role)


def _named(rows: list[LLCActivityLog], action: str) -> LLCActivityLog:
    (row,) = [r for r in rows if r.action == action]
    assert (row.actor_type, row.actor_user_id, row.company_id) == ("user", ADMIN_A, COMPANY_A)
    return row


async def test_a_process_create_update_and_delete_each_write_a_row(factory):  # noqa: ANN001, F811
    role = await _role(factory, COMPANY_A, "Sales")
    svc = ProcessService()
    async with factory() as s:
        proc = await _process(s, role, svc=svc)
        await svc.update(s, COMPANY_A, "p1", actor=ADMIN_A, name="Renamed")
        await svc.delete(s, COMPANY_A, "p1", actor=ADMIN_A)
        await s.commit()
    rows = await _actions(factory)
    assert [r.action for r in rows] == ["process.created", "process.updated", "process.deleted"]
    assert {r.entity_id for r in rows} == {proc.id}
    assert _named(rows, "process.created").after_state["required_skills"] == ["sql"]
    updated = _named(rows, "process.updated")
    assert (updated.before_state["name"], updated.after_state["name"]) == ("Qualify", "Renamed")
    assert _named(rows, "process.deleted").before_state["process_key"] == "p1"


async def test_a_failed_audit_write_fails_a_process_create(factory):  # noqa: ANN001, F811
    role = await _role(factory, COMPANY_A, "Sales")
    svc = ProcessService()
    _refusing(svc)
    async with factory() as s:
        with pytest.raises(ActivityRecordError):
            await _process(s, role, svc=svc)
        await s.rollback()
        assert (await s.execute(sa.select(sa.func.count()).select_from(LLCProcess))).scalar_one() == 0


async def test_replacing_a_graph_writes_a_row_naming_the_workflow_row(factory):  # noqa: ANN001, F811
    role = await _role(factory, COMPANY_A, "Sales")
    async with factory() as s:
        await _process(s, role)
        wf = await _workflow(s, role)
        await GraphService().replace(s, COMPANY_A, "wf", GraphSpec.model_validate(GRAPH), actor=ADMIN_A)
        await s.commit()
    row = _named(await _actions(factory), "workflow.graph_replaced")
    assert row.entity_id == wf.id
    assert (row.after_state["nodes"], row.after_state["transitions"]) == (4, 3)


async def test_a_failed_audit_write_fails_a_graph_replace(factory):  # noqa: ANN001, F811
    role = await _role(factory, COMPANY_A, "Sales")
    svc = GraphService()
    async with factory() as s:
        await _process(s, role)
        await _workflow(s, role)
        _refusing(svc)
        with pytest.raises(ActivityRecordError):
            await svc.replace(s, COMPANY_A, "wf", GraphSpec.model_validate(GRAPH), actor=ADMIN_A)


async def test_granting_and_revoking_a_skill_each_write_a_row(factory):  # noqa: ANN001, F811
    role = await _role(factory, COMPANY_A, "Sales")
    svc = RoleSkillService()
    async with factory() as s:
        grant = await svc.grant(s, COMPANY_A, role, actor=ADMIN_A, skill_name="sql")
        await svc.revoke(s, COMPANY_A, role, grant.id, actor=ADMIN_A)
        await s.commit()
    rows = await _actions(factory)
    assert [r.action for r in rows] == ["role_skill.granted", "role_skill.revoked"]
    assert {r.entity_id for r in rows} == {grant.id}
    assert _named(rows, "role_skill.granted").after_state["skill_name"] == "sql"
    revoked = _named(rows, "role_skill.revoked").before_state
    assert (revoked["role_id"], revoked["skill_name"], revoked["meta_skill_row_id"]) == (str(role), "sql", None)


async def test_a_failed_audit_write_fails_a_skill_grant(factory):  # noqa: ANN001, F811
    role = await _role(factory, COMPANY_A, "Sales")
    svc = RoleSkillService()
    _refusing(svc)
    async with factory() as s:
        with pytest.raises(ActivityRecordError):
            await svc.grant(s, COMPANY_A, role, actor=ADMIN_A, skill_name="sql")
        await s.rollback()
        assert (await s.execute(sa.select(sa.func.count()).select_from(LLCRoleSkill))).scalar_one() == 0


async def test_a_company_os_workflow_update_status_and_delete_reuse_the_legacy_events(factory):  # noqa: ANN001, F811
    """The same ``workflow.updated`` / ``workflow.deleted`` strings ``WorkflowService`` writes, under the row id."""
    role = await _role(factory, COMPANY_A, "Sales")
    svc = CompanyOsWorkflowService()
    async with factory() as s:
        wf = await _workflow(s, role)
        await svc.update(s, COMPANY_A, "wf", actor=ADMIN_A, name="Renamed")
        await svc.update_status(s, COMPANY_A, "wf", "running", actor=ADMIN_A)
        await svc.delete(s, COMPANY_A, "wf", actor=ADMIN_A)
        await s.commit()
        assert (await s.execute(sa.select(Workflow).where(Workflow.id == wf.id))).first() is None
    rows = await _actions(factory)
    events = ActivityEventType
    created, updated, deleted = events.WORKFLOW_CREATED, events.WORKFLOW_UPDATED, events.WORKFLOW_DELETED
    assert [r.action for r in rows] == [created, updated, updated, deleted]
    assert rows[3].before_state == {"workflow_id": "wf", "status": "running", "kind": "workflow"}
    assert {r.entity_id for r in rows} == {wf.id}
    assert rows[1].after_state["changed"] == ["name"] and rows[2].after_state["status"] == "running"


async def test_a_failed_audit_write_fails_a_workflow_update(factory):  # noqa: ANN001, F811
    role = await _role(factory, COMPANY_A, "Sales")
    svc = CompanyOsWorkflowService()
    async with factory() as s:
        await _workflow(s, role)
        _refusing(svc)
        with pytest.raises(ActivityRecordError):
            await svc.update_status(s, COMPANY_A, "wf", "running", actor=ADMIN_A)
        with pytest.raises(ActivityRecordError):
            await svc.delete(s, COMPANY_A, "wf", actor=ADMIN_A)
