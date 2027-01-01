# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Who may read and change a project's team over HTTP (#15766)."""

from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import FastAPI

from api.user_management.dependencies import get_current_user, require_org_context
from llc.api.project_team import router
from llc.deps import get_session
from llc.models.enums import MembershipRole
from llc.models.project_team import LLCProjectMember
from llc.models.sprint import LLCProject
from llc.tests.test_llc_org_chart import session_factory  # noqa: F401
from llc.tests.test_project_team_15766 import (  # noqa: F401 -- fixtures and seeds
    ADMIN,
    _all,
    _no_redis,
    engine,
    seed_person,
    seed_project,
)
from user_management.services import TenantContext


def _client(factory, company: uuid.UUID, user: uuid.UUID) -> httpx.AsyncClient:  # noqa: ANN001
    application = FastAPI()
    application.include_router(router, prefix="/api/llc")

    async def _session():
        async with factory() as session:
            yield session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_current_user] = lambda: {"id": str(user)}
    application.dependency_overrides[require_org_context] = lambda: TenantContext(
        org_id=company, user_id=user, is_platform_admin=False
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://test")


async def _seeded(factory):  # noqa: ANN001, ANN202
    """(company, its project, a plain member of it)."""
    company = uuid.uuid4()
    await seed_person(factory, company, MembershipRole.ADMIN.value)
    member = await seed_person(factory, company)
    return company, await seed_project(factory, company), member


def _writes(base: str, holder: str) -> list[tuple[str, str, dict | None]]:
    body = {"holder": {"type": "user", "id": holder}}
    return [
        ("PUT", f"{base}/manager", body),
        ("PUT", f"{base}/lead", body),
        ("POST", f"{base}/members", body),
        ("DELETE", f"{base}/members/{uuid.uuid4()}", None),
    ]


@pytest.mark.asyncio
async def test_a_member_who_is_not_owner_or_admin_cannot_write(session_factory):  # noqa: F811
    company, project, member = await _seeded(session_factory)
    base = f"/api/llc/projects/{project}/team"
    async with _client(session_factory, company, member.id) as client:
        statuses = [(await client.request(m, u, json=b)).status_code for m, u, b in _writes(base, str(member.id))]
        read = await client.get(base)

    assert statuses == [403, 403, 403, 403]
    assert read.status_code == 200
    assert await _all(session_factory, LLCProjectMember) == []
    (row,) = await _all(session_factory, LLCProject)
    assert (row.manager_user_id, row.lead_user_id) == (None, None)


@pytest.mark.asyncio
async def test_another_companys_project_reads_as_missing(session_factory):  # noqa: F811
    _, project, member = await _seeded(session_factory)
    elsewhere = uuid.uuid4()
    base = f"/api/llc/projects/{project}/team"
    async with _client(session_factory, elsewhere, ADMIN) as client:
        calls = [("GET", base, None), *_writes(base, str(member.id))]
        answers = [await client.request(m, u, json=b) for m, u, b in calls]
        missing = await client.get(f"/api/llc/projects/{uuid.uuid4()}/team")

    assert [(a.status_code, a.json()) for a in answers] == [(404, missing.json())] * 5
    assert await _all(session_factory, LLCProjectMember) == []


@pytest.mark.asyncio
async def test_an_admin_builds_the_team_and_takes_a_member_off(session_factory):  # noqa: F811
    company, project, member = await _seeded(session_factory)
    base = f"/api/llc/projects/{project}/team"
    holder = {"type": "user", "id": str(member.id)}
    async with _client(session_factory, company, ADMIN) as client:
        assert (await client.put(f"{base}/manager", json={"holder": holder})).status_code == 204
        assert (await client.put(f"{base}/lead", json={"holder": holder})).status_code == 204
        added = await client.post(f"{base}/members", json={"holder": holder})
        team = (await client.get(base)).json()
        removed = await client.delete(f"{base}/members/{added.json()['id']}")
        again = await client.delete(f"{base}/members/{added.json()['id']}")
        assert (await client.put(f"{base}/manager", json={"holder": None})).status_code == 204
        emptied = (await client.get(base)).json()

    assert added.status_code == 201, added.text
    assert (team["manager"], team["lead"], team["live"]) == (holder, holder, True)
    assert [m["holder"] for m in team["members"]] == [holder]
    assert added.json()["added_by_user_id"] == str(ADMIN)
    assert (removed.status_code, again.status_code) == (204, 404)
    assert (emptied["manager"], emptied["members"]) == (None, [])


@pytest.mark.asyncio
async def test_a_stranger_or_an_extra_field_is_refused(session_factory):  # noqa: F811
    company, project, member = await _seeded(session_factory)
    stranger = {"type": "user", "id": str(uuid.uuid4())}
    base = f"/api/llc/projects/{project}/team/members"
    async with _client(session_factory, company, ADMIN) as client:
        unknown = await client.post(base, json={"holder": stranger})
        forged = await client.post(
            base, json={"holder": {"type": "user", "id": str(member.id)}, "added_by_user_id": str(member.id)}
        )

    assert (unknown.status_code, forged.status_code) == (422, 422)
    assert await _all(session_factory, LLCProjectMember) == []
