# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The deactivate and delete routes answer when the revocation marker could not be written (#20443, option B).

The REAL user and organisation routers, the real dependency chain (``get_current_user`` overridden to an
admin, then the real platform-admin gate, tenant context, ``get_db_session`` and ``async_session_scope``),
the real services, driven over ASGI. Before this change the marker was written in the dependency's
teardown, after the response: the caller got 200 whatever the store did. Only storage is stood in for: the
epoch store, and a fake session that answers by reading the statement it was given (so a ``deleted_at IS
NULL`` filter is honoured, which a retry of a soft delete depends on).
"""

import datetime
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

import user_management.database as umdb
from api.user_management import dependencies as deps
from api.user_management.organizations import router as org_router
from api.user_management.teams import router as team_router
from api.user_management.users import router as user_router
from autobot_shared import membership_epoch
from autobot_shared.auth.permissions import Role
from autobot_shared.user_management import password_epoch
from autobot_shared.user_management.revocation_outcome import (
    MEMBERSHIP_INCOMPLETE_MESSAGE,
    MEMBERSHIP_NOT_REPEATABLE_MESSAGE,
    MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE,
    RENAME_REVOCATION_INCOMPLETE_MESSAGE,
    REVOCATION_INCOMPLETE_MESSAGE,
    REVOCATION_NOT_REPEATABLE_MESSAGE,
)
from testkit.fake_async_session import FakeAsyncSession, FakeResult
from user_management.services.organization_service import OrganizationService

ORG = uuid.uuid4()
MEMBERS = ("alice", "bob")
NOW = datetime.datetime.now(datetime.timezone.utc)


def _user(uid):
    return SimpleNamespace(
        id=uid, username="alice", email="a@x.io", display_name="A", bio=None, avatar_url=None, org_id=ORG,
        is_active=True, deleted_at=None, is_verified=True, mfa_enabled=False, is_platform_admin=False,
        preferences={}, roles=[], last_login_at=None, created_at=NOW, updated_at=NOW,
    )  # fmt: skip


def _org():
    return SimpleNamespace(
        id=ORG, name="Acme", slug="acme", description=None, settings={}, max_users=-1, is_active=True,
        deleted_at=None, created_at=NOW, updated_at=NOW,
    )  # fmt: skip


TEAM = uuid.uuid4()


def _team():
    return SimpleNamespace(
        id=TEAM, org_id=ORG, name="Core", slug="core", description=None, settings={}, deleted_at=None,
        created_at=NOW, updated_at=NOW, memberships=[],
    )  # fmt: skip


def _answer(user, org, team=None, membership=None):
    """Answer the statements the routes issue, honouring the soft-delete filter like the database."""

    def answer(stmt):
        text = " ".join(str(stmt).split())
        if text.startswith("SELECT organizations.max_users FROM organizations"):
            return FakeResult([org.max_users])  # the user limit an activation keeps to (#24104)
        if "FROM organizations" in text:
            return FakeResult([] if "deleted_at IS NULL" in text and org.deleted_at else [org])
        if text.startswith("SELECT users.username FROM users"):
            return FakeResult(list(MEMBERS))
        if "JOIN team_memberships" in text:
            return FakeResult([ORG])  # the user holds a team in ORG (the membership-epoch bump's read)
        if "count(" in text.lower() and "team_memberships" in text:
            return FakeResult([2])  # two owners: removing one is allowed
        if "FROM team_memberships" in text:
            return FakeResult([membership])
        if "FROM teams" in text:
            return FakeResult([] if "deleted_at IS NULL" in text and team.deleted_at else [team])
        return FakeResult([] if "deleted_at IS NULL" in text and user.deleted_at else [user])

    return answer


class Store:
    """The epoch store: records writes, and fails them while ``down``."""

    def __init__(self):
        self.epochs, self.tries, self.down = {}, [], False

    async def get_epoch(self, subject):
        return self.epochs.get(subject)

    async def set_epoch(self, subject, *, now=None):
        self.tries.append(subject)
        if self.down:
            raise ConnectionError("store down")
        self.epochs[subject] = now or int(time.time())
        return self.epochs[subject]


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(password_epoch, "MEMBERSHIP_EPOCH_BUMP_BACKOFF_SECONDS", 0.0)
    store = Store()
    password_epoch.use_epoch_store(get_epoch=store.get_epoch, set_epoch=store.set_epoch)
    yield store
    password_epoch.reset_epoch_store()


@pytest.fixture(autouse=True)
def bumps(monkeypatch):
    """The membership-epoch store: records bumps, fails them while ``down``; no live Redis is touched."""
    state = SimpleNamespace(bumped=[], down=False)

    async def bump_once(org_id):
        if state.down:
            raise membership_epoch.MembershipEpochBumpError("no Redis client")
        state.bumped.append(org_id)
        return "token"

    monkeypatch.setattr(membership_epoch, "MEMBERSHIP_EPOCH_BUMP_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(membership_epoch, "_bump_once", bump_once)
    return state


@pytest.fixture(autouse=True)
def no_package_part(monkeypatch):
    """The part of an installed package is tested in ``llc/tests/test_organization_deletion_24103.py``."""

    async def nothing(_self, _org_id):
        return None

    monkeypatch.setattr(OrganizationService, "before_deletion", nothing)


@pytest.fixture
def world(monkeypatch):
    """The user, the organisation, the session they live in, and a client onto the real routers."""
    user, org, team = _user(uuid.uuid4()), _org(), _team()
    membership = SimpleNamespace(team_id=TEAM, user_id=user.id, role="owner")
    session = FakeAsyncSession(default_result=_answer(user, org, team, membership))
    session.info = {}
    monkeypatch.setattr(umdb, "get_async_session_factory", lambda: (lambda: session))
    app = FastAPI()
    app.include_router(user_router)
    app.include_router(org_router)
    app.include_router(team_router)
    admin = {"username": "root", "role": Role.ADMIN.value, "is_platform_admin": True}
    app.dependency_overrides[deps.get_current_user] = lambda: admin
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
    client = httpx.AsyncClient(transport=transport, base_url="http://t")
    return SimpleNamespace(
        user=user, org=org, team=team, membership=membership, session=session, transport=transport, client=client
    )


def _reconnect(world):
    """A second request, as a retry would be: the first closed the client."""
    world.client = httpx.AsyncClient(transport=world.transport, base_url="http://t")


async def _post(world, path):
    async with world.client as client:
        return await client.post(path)


async def _delete(world, path):
    async with world.client as client:
        return await client.delete(path)


@pytest.mark.asyncio
async def test_user_deactivate_success_answers_200_and_writes_the_marker_once(world, store, bumps):
    response = await _post(world, f"/users/{world.user.id}/deactivate")

    assert response.status_code == 200 and response.json()["is_active"] is False
    assert store.tries == ["alice"], "written once: the scope's own exit does not run it again"
    assert bumps.bumped == [ORG]


@pytest.mark.asyncio
async def test_user_deactivate_answers_503_when_the_marker_cannot_be_written_and_the_change_stands(world, store):
    store.down = True
    response = await _post(world, f"/users/{world.user.id}/deactivate")

    assert response.status_code == 503
    assert response.json() == {"detail": REVOCATION_INCOMPLETE_MESSAGE}
    assert "alice" not in response.text
    assert world.user.is_active is False and world.session.commits == 1
    assert store.tries == ["alice"] * password_epoch.MEMBERSHIP_EPOCH_BUMP_ATTEMPTS, "the retries ran once, not twice"


@pytest.mark.asyncio
async def test_repeating_a_user_deactivate_after_a_503_writes_the_marker(world, store):
    store.down = True
    assert (await _post(world, f"/users/{world.user.id}/deactivate")).status_code == 503
    store.down = False
    _reconnect(world)

    assert world.user.is_active is False, "the retry meets an already inactive user"
    assert (await _post(world, f"/users/{world.user.id}/deactivate")).status_code == 200
    assert "alice" in store.epochs


@pytest.mark.asyncio
async def test_a_failed_commit_writes_no_marker_and_is_not_reported_as_a_revocation_failure(world, store):
    world.session.commit_error = RuntimeError("deferred constraint")
    with pytest.raises(RuntimeError, match="deferred constraint"):
        await _post(world, f"/users/{world.user.id}/deactivate")

    assert store.tries == []


@pytest.mark.asyncio
async def test_user_soft_delete_503_then_the_repeat_finds_the_soft_deleted_user_and_writes_the_marker(world, store):
    store.down = True
    assert (await _delete(world, f"/users/{world.user.id}")).status_code == 503
    assert world.user.deleted_at is not None
    deleted_at = world.user.deleted_at
    store.down = False
    _reconnect(world)

    assert (await _delete(world, f"/users/{world.user.id}")).status_code == 200
    assert "alice" in store.epochs and world.user.deleted_at == deleted_at, "the first deletion time is kept"


@pytest.mark.asyncio
async def test_org_deactivate_success_marks_every_member_and_answers_200(world, store, bumps):
    response = await _post(world, f"/organizations/{ORG}/deactivate")

    assert response.status_code == 200 and response.json()["is_active"] is False
    assert set(store.epochs) == set(MEMBERS)
    assert bumps.bumped == [ORG]


@pytest.mark.asyncio
async def test_org_deactivate_answers_503_when_markers_fail_the_org_stays_deactivated_and_a_repeat_retries(
    world, store
):
    store.down = True
    response = await _post(world, f"/organizations/{ORG}/deactivate")

    assert response.status_code == 503 and response.json() == {"detail": REVOCATION_INCOMPLETE_MESSAGE}
    assert world.org.is_active is False and world.session.commits == 1
    assert not any(name in response.text for name in MEMBERS)
    store.down = False
    _reconnect(world)

    assert (await _post(world, f"/organizations/{ORG}/deactivate")).status_code == 200
    assert set(store.epochs) == set(MEMBERS)


@pytest.mark.asyncio
async def test_org_soft_delete_repeat_finds_the_soft_deleted_organisation(world, store):
    store.down = True
    assert (await _delete(world, f"/organizations/{ORG}")).status_code == 503
    assert world.org.deleted_at is not None
    store.down = False
    _reconnect(world)

    assert (await _delete(world, f"/organizations/{ORG}")).status_code == 200
    assert set(store.epochs) == set(MEMBERS)


@pytest.mark.asyncio
async def test_a_failed_org_commit_writes_no_markers(world, store):
    world.session.commit_error = RuntimeError("deferred constraint")
    with pytest.raises(RuntimeError, match="deferred constraint"):
        await _post(world, f"/organizations/{ORG}/deactivate")

    assert store.tries == []


@pytest.mark.asyncio
async def test_the_other_callbacks_on_the_session_still_run_when_the_markers_fail(world, store, monkeypatch):
    bumped = []
    monkeypatch.setattr(membership_epoch, "_bump_once", AsyncMock(side_effect=lambda org_id: bumped.append(org_id)))
    store.down = True
    response = await _delete(world, f"/organizations/{ORG}?hard_delete=true")

    assert response.status_code == 503
    assert bumped == [ORG], "the membership bump ran although the markers failed"


@pytest.mark.asyncio
async def test_a_rename_answers_503_saying_it_cannot_be_retried_when_the_marker_fails(world, store):
    store.down = True
    async with world.client as client:
        response = await client.patch(f"/users/{world.user.id}", json={"username": "alice2"})

    assert response.status_code == 503
    assert response.json()["detail"] == RENAME_REVOCATION_INCOMPLETE_MESSAGE
    assert world.user.username == "alice2" and world.session.commits == 1
    assert set(store.tries) == {"alice"}, "the marker is for the name the tokens carry"


@pytest.mark.asyncio
async def test_user_deactivate_answers_503_when_the_membership_bump_fails_the_change_stands_and_a_repeat_bumps(
    world, store, bumps
):
    bumps.down = True
    response = await _post(world, f"/users/{world.user.id}/deactivate")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_INCOMPLETE_MESSAGE}
    assert world.user.is_active is False and world.session.commits == 1
    assert "alice" in store.epochs, "the revocation marker was written; only the bump failed"
    bumps.down = False
    _reconnect(world)

    assert (await _post(world, f"/users/{world.user.id}/deactivate")).status_code == 200
    assert bumps.bumped == [ORG]


@pytest.mark.asyncio
async def test_the_revocation_message_wins_when_both_the_marker_and_the_bump_fail(world, store, bumps):
    store.down = bumps.down = True
    response = await _post(world, f"/users/{world.user.id}/deactivate")

    assert response.status_code == 503 and response.json() == {"detail": REVOCATION_INCOMPLETE_MESSAGE}


@pytest.mark.asyncio
async def test_org_deactivate_answers_503_when_the_membership_bump_fails_and_a_repeat_bumps(world, store, bumps):
    bumps.down = True
    response = await _post(world, f"/organizations/{ORG}/deactivate")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_INCOMPLETE_MESSAGE}
    assert world.org.is_active is False and world.session.commits == 1
    bumps.down = False
    _reconnect(world)

    assert (await _post(world, f"/organizations/{ORG}/deactivate")).status_code == 200
    assert bumps.bumped == [ORG]


@pytest.mark.asyncio
async def test_activate_answers_503_when_the_membership_bump_fails_and_a_repeat_bumps(world, store, bumps):
    world.user.is_active = False
    bumps.down = True
    response = await _post(world, f"/users/{world.user.id}/activate")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_INCOMPLETE_MESSAGE}
    assert world.user.is_active is True and world.session.commits == 1
    bumps.down = False
    _reconnect(world)

    assert (await _post(world, f"/users/{world.user.id}/activate")).status_code == 200
    assert bumps.bumped == [ORG], "the repeat meets an already active user and still queues the bump"


@pytest.mark.asyncio
async def test_user_hard_delete_bump_failure_answers_503_saying_not_to_repeat(world, store, bumps):
    bumps.down = True
    response = await _delete(world, f"/users/{world.user.id}?hard_delete=true")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_NOT_REPEATABLE_MESSAGE}
    assert world.user in world.session.deleted and world.session.commits == 1


@pytest.mark.asyncio
async def test_org_hard_delete_bump_failure_answers_503_saying_not_to_repeat(world, store, bumps):
    bumps.down = True
    response = await _delete(world, f"/organizations/{ORG}?hard_delete=true")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_NOT_REPEATABLE_MESSAGE}
    assert world.org in world.session.deleted and world.session.commits == 1


@pytest.mark.asyncio
async def test_user_soft_delete_bump_failure_answers_503_and_the_repeat_requeues_the_bump(world, store, bumps):
    bumps.down = True
    response = await _delete(world, f"/users/{world.user.id}")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_INCOMPLETE_MESSAGE}
    assert world.user.deleted_at is not None
    bumps.down = False
    _reconnect(world)

    assert (await _delete(world, f"/users/{world.user.id}")).status_code == 200
    assert bumps.bumped == [ORG], "the repeat finds the soft-deleted user (include_deleted) and queues the bump"


@pytest.mark.asyncio
async def test_org_soft_delete_bump_failure_answers_503_and_the_repeat_requeues_the_bump(world, store, bumps):
    bumps.down = True
    response = await _delete(world, f"/organizations/{ORG}")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_INCOMPLETE_MESSAGE}
    assert world.org.deleted_at is not None
    bumps.down = False
    _reconnect(world)

    assert (await _delete(world, f"/organizations/{ORG}")).status_code == 200
    assert bumps.bumped == [ORG]


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?hard_delete=true"])
async def test_team_delete_bump_failure_answers_503_saying_not_to_repeat(world, store, bumps, query):
    bumps.down = True
    response = await _delete(world, f"/teams/{TEAM}{query}")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_NOT_REPEATABLE_MESSAGE}
    assert world.session.commits == 1
    assert (world.team.deleted_at is not None) or (world.team in world.session.deleted)


@pytest.mark.asyncio
async def test_team_delete_success_bumps_the_organisation_once(world, store, bumps):
    response = await _delete(world, f"/teams/{TEAM}")

    assert response.status_code == 200 and bumps.bumped == [ORG]


@pytest.mark.asyncio
async def test_team_member_removal_bump_failure_answers_503_saying_not_to_repeat(world, store, bumps):
    bumps.down = True
    response = await _delete(world, f"/teams/{TEAM}/members/{world.user.id}")

    assert response.status_code == 503 and response.json() == {"detail": MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE}
    assert world.membership in world.session.deleted and world.session.commits == 1


@pytest.mark.asyncio
async def test_user_hard_delete_marker_failure_answers_503_saying_not_to_repeat_and_the_repeat_is_404(world, store):
    store.down = True
    response = await _delete(world, f"/users/{world.user.id}?hard_delete=true")

    assert response.status_code == 503 and response.json() == {"detail": REVOCATION_NOT_REPEATABLE_MESSAGE}
    assert world.user in world.session.deleted and world.session.commits == 1
    world.session.default_result = lambda stmt: FakeResult([])  # the row is gone
    _reconnect(world)

    assert (await _delete(world, f"/users/{world.user.id}?hard_delete=true")).status_code == 404


@pytest.mark.asyncio
async def test_org_hard_delete_marker_failure_answers_503_saying_not_to_repeat(world, store):
    store.down = True
    response = await _delete(world, f"/organizations/{ORG}?hard_delete=true")

    assert response.status_code == 503 and response.json() == {"detail": REVOCATION_NOT_REPEATABLE_MESSAGE}
    assert world.org in world.session.deleted and world.session.commits == 1


@pytest.mark.asyncio
async def test_a_repeated_team_delete_is_404_so_not_repeating_is_true(world, store):
    assert (await _delete(world, f"/teams/{TEAM}")).status_code == 200
    assert world.team.deleted_at is not None
    _reconnect(world)

    assert (await _delete(world, f"/teams/{TEAM}")).status_code == 404


@pytest.mark.asyncio
async def test_a_repeated_member_removal_is_400_so_not_repeating_is_true(world, store):
    assert (await _delete(world, f"/teams/{TEAM}/members/{world.user.id}")).status_code == 200
    assert world.membership in world.session.deleted
    answer = world.session.default_result
    # The membership row is gone; the team is still there, and asked for first (#24104).
    world.session.default_result = lambda stmt: (
        FakeResult([]) if "FROM team_memberships" in " ".join(str(stmt).split()) else answer(stmt)
    )
    _reconnect(world)

    assert (await _delete(world, f"/teams/{TEAM}/members/{world.user.id}")).status_code == 400
