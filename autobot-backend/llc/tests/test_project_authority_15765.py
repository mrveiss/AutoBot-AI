# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A project's lead, status and lifecycle carry authority, so owners and admins change them (#15765)."""

from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import FastAPI

from api.user_management.dependencies import get_current_user, require_org_context
from llc.api.project_grants import router as grants_router
from llc.api.sprints import router as sprints_router
from llc.deps import get_session
from llc.models.activity import LLCActivityLog
from llc.models.sprint import LLCProgram, LLCProject
from llc.tests import _e2e_harness as harness
from llc.tests.test_card_edit_rule_15765 import engine, session_factory  # noqa: F401
from llc.tests.test_project_team_15766 import ADMIN, _all, _company, _no_redis, seed_person, seed_project  # noqa: F401
from user_management.models.base import Base
from user_management.services import TenantContext


def _client(factory, company: uuid.UUID, user: uuid.UUID) -> httpx.AsyncClient:  # noqa: ANN001
    app = FastAPI()
    app.include_router(sprints_router, prefix="/api/llc")
    app.include_router(grants_router, prefix="/api/llc")

    async def _session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_current_user] = lambda: {"id": str(user)}
    app.dependency_overrides[require_org_context] = lambda: TenantContext(
        org_id=company, user_id=user, is_platform_admin=False
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _project_row(factory, project: uuid.UUID) -> LLCProject:  # noqa: ANN001
    async with factory() as session:
        return await session.get(LLCProject, project)


@pytest.mark.asyncio
async def test_a_member_may_rename_but_not_change_lead_status_or_lifecycle(session_factory):  # noqa: F811
    company = await _company(session_factory)
    member = await seed_person(session_factory, company)
    project = await seed_project(session_factory, company)
    url = f"/api/llc/projects/{project}"

    async with _client(session_factory, company, member.id) as client:
        renamed = await client.patch(url, json={"name": "New", "status": "in_progress"})
        refused = [
            (await client.patch(url, json={"lead_user_id": str(member.id)})).status_code,
            (await client.patch(url, json={"status": "completed"})).status_code,
            (await client.post(f"{url}/archive")).status_code,
        ]

    row = await _project_row(session_factory, project)
    assert (renamed.status_code, refused) == (200, [403, 403, 403])
    assert (row.name, row.lead_user_id, row.status, row.lifecycle_state) == ("New", None, "in_progress", "active")


@pytest.mark.asyncio
async def test_an_admin_names_the_lead_through_the_team_service(session_factory):  # noqa: F811
    company = await _company(session_factory)
    person = await seed_person(session_factory, company)
    project = await seed_project(session_factory, company)

    async with _client(session_factory, company, ADMIN) as client:
        changed = await client.patch(
            f"/api/llc/projects/{project}", json={"lead_user_id": str(person.id), "status": "planned"}
        )

    row = await _project_row(session_factory, project)
    assert changed.status_code == 200, changed.text
    assert (row.lead_user_id, row.status) == (person.id, "planned")
    assert "project.lead_set" in [entry.action for entry in await _all(session_factory, LLCActivityLog)]


@pytest.mark.asyncio
async def test_creating_a_project_gives_no_right_to_grant_on_it(session_factory):  # noqa: F811
    company = await _company(session_factory)
    member = await seed_person(session_factory, company)
    program = uuid.uuid4()
    async with session_factory() as session:
        table = LLCProgram.__table__
        harness._scrub_pg_server_defaults(table)
        harness._clientside_timestamps(table)
        connection = await session.connection()
        await connection.run_sync(lambda c: Base.metadata.create_all(c, tables=[table]))
        session.add(LLCProgram(id=program, company_id=company, name="Program", status="active"))
        await session.commit()

    async with _client(session_factory, company, member.id) as client:
        created = await client.post(f"/api/llc/programs/{program}/projects", json={"name": "Mine"})
        granted = await client.post(
            f"/api/llc/projects/{created.json()['id']}/grants",
            json={"holder": {"type": "user", "id": str(member.id)}, "capability": "contact.write"},
        )
        as_lead = await client.post(
            f"/api/llc/programs/{program}/projects", json={"name": "Led", "lead_user_id": str(member.id)}
        )

    assert (created.status_code, granted.status_code, as_lead.status_code) == (201, 403, 403)
