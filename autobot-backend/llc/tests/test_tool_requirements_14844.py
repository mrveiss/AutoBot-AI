# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A role's tools against what its workflows need (#14844, and the tool view of #14852).

Real services and routes on SQLite. Each test names the change that turns it red.
"""

from __future__ import annotations

import uuid
from typing import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.tool_sdk.registry import get_tool_registry
from llc.api.company_os import router as company_os_router
from llc.api.tools import router as tools_router
from llc.deps import get_session
from llc.models.activity import LLCActivityLog
from llc.models.company_os import LLCProcess, LLCRoleSkill, LLCWorkflowNode, LLCWorkflowTransition
from llc.models.company_tool import LLCCompanyTool
from llc.models.enums import MembershipRole
from llc.models.membership import LLCCompanyMembership
from llc.models.role_rate import LLCRoleRate
from llc.models.role_tool import LLCRoleTool
from llc.models.role_workflow import LLCRoleWorkflow
from llc.services.tool_requirements import ShortfallState, required_tools_for_workflow, role_shortfall

# Registers the SQLite compile shims for postgresql.JSONB / postgresql.UUID.
from llc.tests import _e2e_harness as harness
from models.workflow import Workflow
from user_management.models.base import Base
from user_management.models.role import Role
from user_management.services import TenantContext

COMPANY, OTHER_COMPANY = uuid.uuid4(), uuid.uuid4()
ADMIN, MEMBER = uuid.uuid4(), uuid.uuid4()
_TABLES = [
    model.__table__
    for model in (
        LLCActivityLog,
        Role,
        Workflow,
        LLCProcess,
        LLCWorkflowNode,
        LLCWorkflowTransition,
        LLCRoleSkill,
        LLCRoleWorkflow,
        LLCRoleTool,
        LLCRoleRate,
        LLCCompanyTool,
        LLCCompanyMembership,
    )
]


class _Meta:
    def __init__(self, name: str) -> None:
        self.name, self.description, self.tags = name, "", []


@pytest.fixture
def registry(monkeypatch):  # noqa: ANN001, ANN201
    """The registry knows exactly ``crm`` and ``mail``."""
    monkeypatch.setattr(get_tool_registry(), "list_tools", lambda **_: [_Meta("crm"), _Meta("mail")])


@pytest_asyncio.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    for table in _TABLES:
        harness._scrub_pg_server_defaults(table)
        harness._clientside_timestamps(table)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=_TABLES))
    maker = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )
    async with maker() as s:
        for user, role in ((ADMIN, MembershipRole.ADMIN), (MEMBER, MembershipRole.MEMBER)):
            s.add(LLCCompanyMembership(id=uuid.uuid4(), company_id=COMPANY, user_id=user, role=role.value))
        await s.commit()
    yield maker
    await engine.dispose()


def client(maker, user: uuid.UUID = ADMIN, company: uuid.UUID = COMPANY) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(tools_router, prefix="/api/llc")
    app.include_router(company_os_router, prefix="/api/llc")

    async def _session():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_current_user] = lambda: {"id": str(user)}
    app.dependency_overrides[require_org_context] = lambda: TenantContext(
        org_id=company, user_id=user, is_platform_admin=False
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def role(maker, *tools: str, name: str = "Sales") -> uuid.UUID:
    async with maker() as s:
        row = Role(id=uuid.uuid4(), org_id=COMPANY, name=name)
        s.add(row)
        for tool in tools:
            s.add(LLCRoleTool(id=uuid.uuid4(), company_id=COMPANY, role_id=row.id, tool_name=tool))
        await s.commit()
        return row.id


async def process(maker, required: list | None) -> uuid.UUID:
    key = uuid.uuid4().hex
    async with maker() as s:
        row = LLCProcess(
            id=uuid.uuid4(),
            company_id=COMPANY,
            process_key=key,
            name=key,
            owner_role_id=uuid.uuid4(),
            required_skills=[],
            required_tools=required,
        )
        s.add(row)
        await s.commit()
        return row.id


async def workflow(maker, workflow_id: str, *, processes=(), calls=(), attach_to=None, owner=None, row_id=None):
    """A workflow with a Start node, one node per process and per called meta skill."""
    row_id = row_id or uuid.uuid4()
    async with maker() as s:
        kind = "workflow" if owner or attach_to else "meta_skill"
        s.add(
            Workflow(
                id=row_id,
                workflow_id=workflow_id,
                company_id=COMPANY,
                kind=kind,
                owner_role_id=owner,
                definition={},
                trigger_config={},
            )
        )
        specs = [("start", {})]
        specs += [("process", {"process_id": p}) for p in processes]
        specs += [("meta_skill", {"meta_skill_row_id": m}) for m in calls]
        for index, (node_kind, ref) in enumerate(specs):
            s.add(
                LLCWorkflowNode(
                    id=uuid.uuid4(),
                    company_id=COMPANY,
                    workflow_row_id=row_id,
                    node_key=f"n{index}",
                    kind=node_kind,
                    **ref,
                )
            )
        if attach_to:
            s.add(LLCRoleWorkflow(id=uuid.uuid4(), company_id=COMPANY, role_id=attach_to, workflow_id=workflow_id))
        await s.commit()
    return row_id


async def attach(maker, role_id: uuid.UUID, workflow_id: str) -> None:
    async with maker() as s:
        s.add(LLCRoleWorkflow(id=uuid.uuid4(), company_id=COMPANY, role_id=role_id, workflow_id=workflow_id))
        await s.commit()


async def _states(maker) -> dict:
    async with maker() as s:
        return {row.workflow_id: row for row in await role_shortfall(s, COMPANY)}


@pytest.mark.asyncio
async def test_required_tools_come_from_the_processes_and_called_meta_skills(factory) -> None:
    """Red when the walk stops at the workflow's own nodes, or keeps the action on the tool name."""
    meta = await workflow(factory, "meta", processes=[await process(factory, ["mail:send"])])
    sales = await role(factory)
    await workflow(factory, "wf", processes=[await process(factory, ["crm"])], calls=[meta], attach_to=sales)

    async with factory() as s:
        required = await required_tools_for_workflow(s, COMPANY, "wf")

    assert required.measured is True
    assert required.tools == frozenset({"crm", "mail"})


@pytest.mark.asyncio
async def test_the_shortfall_is_reported_per_role(factory) -> None:
    """Red when held tools are pooled across roles instead of read for the pair's role."""
    short = await role(factory, "crm", name="Short")
    full = await role(factory, "crm", "mail", name="Full")
    await workflow(factory, "wf", processes=[await process(factory, ["crm", "mail"])], attach_to=short)
    await attach(factory, full, "wf")

    async with factory() as s:
        rows = {row.role_id: row for row in await role_shortfall(s, COMPANY)}

    assert (rows[short].state, rows[short].missing) == (ShortfallState.MISSING, ("mail",))
    assert (rows[full].state, rows[full].missing) == (ShortfallState.OK, ())


@pytest.mark.asyncio
async def test_what_cannot_be_analysed_is_never_ok(factory) -> None:
    """Red when an undeclared process, an unresolved id or an empty graph reads as "needs nothing"."""
    sales = await role(factory, "crm")
    await attach(factory, sales, "unresolved")
    await workflow(factory, "no-steps", attach_to=sales)
    await workflow(factory, "undeclared", processes=[await process(factory, None)], attach_to=sales)
    half = [await process(factory, ["crm"]), await process(factory, None)]
    await workflow(factory, "half", processes=half, attach_to=sales)
    await workflow(factory, "declared-none", processes=[await process(factory, [])], attach_to=sales)

    states = {key: row.state for key, row in (await _states(factory)).items()}

    assert states == {
        "unresolved": ShortfallState.NOT_MEASURED,
        "no-steps": ShortfallState.NOT_MEASURED,
        "undeclared": ShortfallState.NOT_MEASURED,
        "half": ShortfallState.NOT_MEASURED,
        "declared-none": ShortfallState.OK,
    }


@pytest.mark.asyncio
async def test_a_known_gap_is_missing_even_when_other_steps_declare_nothing(factory) -> None:
    """Red when an undeclared step hides the gap that is already known."""
    sales = await role(factory)
    steps = [await process(factory, ["crm"]), await process(factory, None)]
    await workflow(factory, "wf", processes=steps, attach_to=sales)

    row = (await _states(factory))["wf"]

    assert (row.state, row.missing, row.measured) == (ShortfallState.MISSING, ("crm",), False)


@pytest.mark.asyncio
async def test_a_workflow_a_role_owns_is_checked_without_an_attachment(factory) -> None:
    """Red when only ``llc_role_workflows`` is read."""
    sales = await role(factory)
    await workflow(factory, "owned", processes=[await process(factory, ["crm"])], owner=sales)

    assert (await _states(factory))["owned"].missing == ("crm",)


@pytest.mark.asyncio
async def test_meta_skills_that_call_each_other_terminate(factory) -> None:
    """Red when the walk keeps no set of visited graphs."""
    first, second = uuid.uuid4(), uuid.uuid4()
    await workflow(factory, "a", processes=[await process(factory, ["crm"])], calls=[second], row_id=first)
    await workflow(factory, "b", calls=[first], row_id=second)

    async with factory() as s:
        assert (await required_tools_for_workflow(s, COMPANY, "a")).tools == frozenset({"crm"})


@pytest.mark.asyncio
async def test_usage_says_which_workflows_need_the_tool_before_it_is_detached(factory) -> None:
    """Red when ``required_by`` is empty, or an unmeasured workflow is left out of both lists."""
    sales = await role(factory, "crm", "mail")
    await workflow(factory, "needs", processes=[await process(factory, ["crm"])], attach_to=sales)
    await workflow(factory, "does-not", processes=[await process(factory, ["mail"])], attach_to=sales)
    await attach(factory, sales, "unresolved")

    async with client(factory) as c:
        usage = (await c.get(f"/api/llc/tools/{COMPANY}/crm/usage")).json()

    assert usage["role_ids"] == [str(sales)]
    assert usage["required_by"] == [{"role_id": str(sales), "workflow_id": "needs"}]
    assert usage["not_measured"] == [{"role_id": str(sales), "workflow_id": "unresolved"}]


@pytest.mark.asyncio
async def test_the_shortfall_route_follows_company_access(factory) -> None:
    """Red when the route drops ``assert_company_access``."""
    async with client(factory, company=OTHER_COMPANY) as c:
        assert (await c.get(f"/api/llc/tools/{COMPANY}/shortfall")).status_code == 404
    async with client(factory, user=MEMBER) as c:
        assert (await c.get(f"/api/llc/tools/{COMPANY}/shortfall")).json() == {"rows": []}


@pytest.mark.asyncio
async def test_a_process_declares_registered_tools_and_the_graph_warns(factory, registry) -> None:
    """Red when a name is not checked against the registry, or the graph says nothing about the gap."""
    sales = await role(factory)
    base = "/api/llc/company-os"
    body = {"process_key": "p1", "name": "Qualify", "owner_role_id": str(sales)}
    graph = {
        "nodes": [
            {"key": "s", "kind": "start"},
            {"key": "a", "kind": "process", "process_key": "p1"},
            {"key": "e", "kind": "end", "end_outcome": "done"},
        ],
        "transitions": [
            {"from_node": "s", "kind": "success", "to_node": "a"},
            {"from_node": "a", "kind": "success", "to_node": "e"},
        ],
    }
    async with client(factory) as c:
        unknown = await c.post(f"{base}/processes", json={**body, "required_tools": ["nope"]})
        made = await c.post(f"{base}/processes", json={**body, "required_tools": ["crm:Send", "crm:send"]})
        await c.post(f"{base}/workflows", json={"workflow_id": "wf", "owner_role_id": str(sales)})
        report = await c.post(f"{base}/workflows/wf/graph/validate", json=graph)
        cleared = await c.patch(f"{base}/processes/p1", json={"required_tools": None})

    assert unknown.status_code == 400
    assert made.json()["required_tools"] == ["crm:send"]
    assert "node 'a': the owner role does not carry tool 'crm'" in report.json()["warnings"]
    assert cleared.json()["required_tools"] is None
