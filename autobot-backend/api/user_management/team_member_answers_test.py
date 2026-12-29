# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The team and organisation routes answer from a real async session (#24086, #24089).

Adding a member and changing a member's role answered 500: the answer names the member's user, which was
not loaded, and an async session refuses to load it at that point. Tests with a replaced service or session
could not see it, so here only the identity and the database are replaced.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, get_db_session
from api.user_management.router import router as user_management_router
from autobot_shared.db_session import async_session_scope
from autobot_shared.time_utils import now_utc
from autobot_shared.user_management.team_service import TeamService
from tests.helpers._sqlite_test_engine import real_savepoint_session_factory
from user_management.models import AuditLog, Organization, Team, TeamMembership, User

_ORG, _ADMIN, _MEMBER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
_OTHER_ORG, _STRANGER, _DELETED, _UNKNOWN = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
_CALLER = {"role": "admin", "is_platform_admin": True, "user_id": str(_ADMIN), "org_id": str(_ORG)}


def _user(user_id: uuid.UUID, name: str, org_id: uuid.UUID = _ORG, deleted_at=None) -> User:
    return User(
        id=user_id,
        org_id=org_id,
        deleted_at=deleted_at,
        email=f"{name}@example.test",
        username=name,
        display_name=name.title(),
        is_platform_admin=False,
        is_active=True,
        is_verified=False,
        mfa_enabled=False,
        preferences={},
    )


@pytest_asyncio.fixture
async def database():
    tables = [model.__table__ for model in (Organization, User, Team, TeamMembership, AuditLog)]
    async for factory in real_savepoint_session_factory(tables):
        async with factory() as session, session.begin():
            session.add(Organization(id=_ORG, name="Example", slug="example", settings={}))
            session.add(Organization(id=_OTHER_ORG, name="Other", slug="other", settings={}))
            session.add_all([_user(_ADMIN, "ada"), _user(_MEMBER, "bob"), _user(_STRANGER, "eve", _OTHER_ORG)])
            session.add(_user(_DELETED, "dan", deleted_at=now_utc()))
        yield factory


@pytest_asyncio.fixture
async def client(database):
    async def _session():
        async with async_session_scope(database) as session:
            yield session

    app = FastAPI()
    app.include_router(user_management_router)
    app.dependency_overrides[get_current_user] = lambda: _CALLER
    app.dependency_overrides[get_db_session] = _session
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/user-management") as http:
        yield http


async def _new_team(client) -> dict:
    answer = await client.post("/teams", json={"name": "Docs"})
    assert answer.status_code == 201, answer.text
    return answer.json()["team"]


async def test_a_new_team_counts_its_owner(client) -> None:
    team = await _new_team(client)
    assert team["member_count"] == 1
    (owner,) = (await client.get(f"/teams/{team['id']}/members")).json()
    assert (owner["username"], owner["role"]) == ("ada", "owner")


async def test_an_admin_whose_account_is_in_another_organization_can_make_a_team(client, monkeypatch) -> None:
    monkeypatch.setitem(_CALLER, "user_id", str(_STRANGER))
    team = await _new_team(client)
    (owner,) = (await client.get(f"/teams/{team['id']}/members")).json()
    assert (owner["username"], owner["role"]) == ("eve", "owner")


async def test_a_person_sees_the_teams_they_are_in(client) -> None:
    team = await _new_team(client)
    answer = await client.get("/teams/my-teams")
    assert answer.status_code == 200, answer.text
    assert [(found["id"], found["member_count"]) for found in answer.json()] == [(team["id"], 1)]


async def test_an_added_member_is_answered_by_name_and_stays(client) -> None:
    members = f"/teams/{(await _new_team(client))['id']}/members"
    answer = await client.post(f"{members}/{_MEMBER}", params={"role": "admin"})
    assert answer.status_code == 201, answer.text
    member = answer.json()["member"]
    assert (member["username"], member["email"], member["role"]) == ("bob", "bob@example.test", "admin")
    assert {m["username"] for m in (await client.get(members)).json()} == {"ada", "bob"}


async def test_a_changed_role_is_answered_with_the_name_and_stays(client) -> None:
    members = f"/teams/{(await _new_team(client))['id']}/members"
    assert (await client.post(f"{members}/{_MEMBER}")).status_code == 201
    answer = await client.patch(f"{members}/{_MEMBER}", json={"role": "admin"})
    assert answer.status_code == 200, answer.text
    changed = answer.json()
    assert (changed["username"], changed["email"], changed["role"]) == ("bob", "bob@example.test", "admin")
    assert {m["username"]: m["role"] for m in (await client.get(members)).json()} == {"ada": "owner", "bob": "admin"}


@pytest.mark.parametrize("person", [_STRANGER, _DELETED, _UNKNOWN], ids=["other organization", "deleted", "unknown"])
async def test_a_person_who_does_not_belong_is_refused_like_an_unknown_one(client, person) -> None:
    members = f"/teams/{(await _new_team(client))['id']}/members"
    answer = await client.post(f"{members}/{person}")
    assert (answer.status_code, answer.json()) == (404, {"detail": "Not found"})
    assert [m["username"] for m in (await client.get(members)).json()] == ["ada"]


async def test_a_membership_of_a_deleted_team_is_neither_locked_nor_changed(client, database, monkeypatch) -> None:
    team = f"/teams/{(await _new_team(client))['id']}"
    assert (await client.post(f"{team}/members/{_MEMBER}")).status_code == 201
    async with database() as session, session.begin():
        await session.execute(update(Team).values(deleted_at=now_utc()))
    lock = AsyncMock()
    monkeypatch.setattr(TeamService, "_lock_team", lock)
    assert (await client.patch(f"{team}/members/{_MEMBER}", json={"role": "admin"})).status_code == 404
    assert (await client.delete(f"{team}/members/{_MEMBER}")).status_code == 404
    lock.assert_not_awaited()


async def test_the_same_person_added_twice_at_once_is_a_conflict(client, monkeypatch) -> None:
    members = f"/teams/{(await _new_team(client))['id']}/members"
    monkeypatch.setattr(TeamService, "_get_membership", AsyncMock(return_value=None))  # neither saw the other
    assert (await client.post(f"{members}/{_MEMBER}")).status_code == 201
    assert (await client.post(f"{members}/{_MEMBER}")).status_code == 409
    assert len((await client.get(members)).json()) == 2


async def test_the_statistics_run_one_query_at_a_time(client, monkeypatch) -> None:
    await _new_team(client)
    execute, running, most = AsyncSession.execute, 0, 0

    async def _counted(self, *args, **kwargs):
        nonlocal running, most
        running += 1
        most = max(most, running)
        try:
            await asyncio.sleep(0)  # a second query started at the same time would get its turn here
            return await execute(self, *args, **kwargs)
        finally:
            running -= 1

    monkeypatch.setattr(AsyncSession, "execute", _counted)
    answer = await client.get(f"/organizations/{_ORG}/stats")
    assert answer.status_code == 200, answer.text
    assert answer.json()["users"] == {"current": 2, "max": "unlimited", "can_add": True}
    assert answer.json()["teams"] == {"current": 1}
    assert most == 1
