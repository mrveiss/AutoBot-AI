# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SCIM deprovisioning answers when the revocation marker could not be written (#20443, option B).

The REAL SCIM router and the real shared ``UserService`` logic, driven over ASGI with the real
``async_session_scope`` as the session dependency. Before this change the marker was written in the
dependency's teardown, after the response, so the IdP was told 200/204 whatever the store did. Only
storage is stood in for: the epoch store, the session, and the user lookup (this package stubs the ORM, so
the lookup is a small override that honours ``include_deleted`` as the database filter does).
"""

import datetime
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from autobot_shared import membership_epoch
from autobot_shared.db_session import async_session_scope
from autobot_shared.user_management import password_epoch
from autobot_shared.user_management.last_platform_admin import (
    LAST_PLATFORM_ADMIN_CODE,
    LAST_PLATFORM_ADMIN_RETRY_CODE,
    LastPlatformAdminError,
    LastPlatformAdminRetry,
)
from autobot_shared.user_management.revocation_outcome import (
    MEMBERSHIP_INCOMPLETE_MESSAGE,
    REVOCATION_INCOMPLETE_MESSAGE,
)
from autobot_shared.user_management.user_service_errors import DuplicateUserError
from testkit.fake_async_session import FakeAsyncSession

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import SLM_ROOT, USER_SERVICE_BASE_LAYER, import_modules_with_real_orm  # noqa: E402

_PROVISIONING = "user_management.services.scim_provisioning"
# The root conftest stubs ``user_management.services`` as a non-package, so the new module is file-loaded.
provisioning, scim, base_service, *_, user_service = import_modules_with_real_orm(
    (
        "api.scim",
        "autobot_shared.user_management.base_service",
        *USER_SERVICE_BASE_LAYER,
        "autobot_shared.user_management.user_service",
    ),
    path_loaded={_PROVISIONING: SLM_ROOT / "user_management" / "services" / "scim_provisioning.py"},
)
TenantContext, UserService = base_service.TenantContext, user_service.UserService
from fastapi import FastAPI  # noqa: E402

#: The package guard replaces ``httpx.AsyncClient`` while a test runs (it refuses a live health poll). This test
#: talks to an in-process ASGI app, not the network, so it keeps the class as it stood at import.
_AsyncClient = httpx.AsyncClient

NOW = datetime.datetime.now(datetime.timezone.utc)


def _user(active=True):
    return SimpleNamespace(
        id=uuid.uuid4(), username="alice", email="a@x.io", display_name="A", full_name="A B", is_active=active,
        deleted_at=None, scim_external_id=None, created_at=NOW, updated_at=NOW,
        org_id=None,  # the lifecycle reads it to queue the knowledge-base epoch bump (#20443); none: nothing to bump
    )  # fmt: skip


class Store:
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


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(password_epoch, "MEMBERSHIP_EPOCH_BUMP_BACKOFF_SECONDS", 0.0)
    store = Store()
    password_epoch.use_epoch_store(get_epoch=store.get_epoch, set_epoch=store.set_epoch)
    yield store
    password_epoch.reset_epoch_store()


def _client(user, monkeypatch, last_admin=False):
    class Service(UserService):
        user_model = SimpleNamespace()

        async def update_user(self, user_id, **changes):  # records what a refused request must not have done
            session.profile_writes.append(changes)

        async def get_user(self, user_id, *, include_deleted=False):
            return None if user.deleted_at and not include_deleted else user

        async def _audit_log(self, *args, **kwargs):
            session.audits.append(kwargs.get("outcome") or args[4:])

    calls = []

    async def database_check(_session, _model, _user_id):  # the DB query; the guard, audit and refusal are real
        calls.append(1)
        if last_admin == "late" and len(calls) == 1:  # passes the early check, refuses while the changes apply
            return
        if last_admin == "retry":
            raise LastPlatformAdminRetry()
        if last_admin:  # True, or "late" on its second call
            raise LastPlatformAdminError()

    # The module whose globals the service's own method reads (the helper may load it under another object).
    monkeypatch.setitem(UserService._guard_last_admin.__globals__, "ensure_not_last_platform_admin", database_check)
    monkeypatch.setattr(scim, "UserService", Service)
    monkeypatch.setattr(provisioning, "UserService", Service)  # provision_user reads its own module's name
    monkeypatch.setattr(scim, "TenantContext", TenantContext)
    session = FakeAsyncSession()
    session.info, session.profile_writes, session.audits = {}, [], []

    async def db():
        async with async_session_scope(lambda: session) as scoped:
            yield scoped

    app = FastAPI()
    app.include_router(scim.router)
    app.dependency_overrides[scim._get_slm_db] = db
    app.dependency_overrides[scim._require_scim_bearer] = lambda: None
    return session, httpx.ASGITransport(app=app, raise_app_exceptions=True)


def _patch_inactive():
    return {"Operations": [{"op": "replace", "path": "active", "value": False}]}


async def _call(transport, method, path, **kwargs):
    async with _AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.asyncio
async def test_deprovisioning_answers_200_and_writes_the_marker_once(store, monkeypatch):
    user = _user()
    _session, transport = _client(user, monkeypatch)
    response = await _call(transport, "PATCH", f"/scim/v2/Users/{user.id}", json=_patch_inactive())

    assert response.status_code == 200 and user.is_active is False
    assert store.tries == ["alice"]


@pytest.mark.asyncio
async def test_deprovisioning_answers_a_scim_503_when_the_marker_fails_and_the_change_stands(store, monkeypatch):
    user = _user()
    session, transport = _client(user, monkeypatch)
    store.down = True
    response = await _call(transport, "PATCH", f"/scim/v2/Users/{user.id}", json=_patch_inactive())

    assert response.status_code == 503
    # The module's own error shape: the SCIM body sits under ``detail`` (as for its 401 and 409), with no scimType.
    assert response.json() == {
        "detail": {
            "schemas": [provisioning.SCIM_ERROR_SCHEMA],
            "detail": REVOCATION_INCOMPLETE_MESSAGE,
            "status": "503",
        }
    }
    assert user.is_active is False and session.commits == 1
    assert store.tries == ["alice"] * password_epoch.MEMBERSHIP_EPOCH_BUMP_ATTEMPTS, "run once, not again at scope exit"


@pytest.mark.asyncio
async def test_repeating_the_request_for_an_already_inactive_user_writes_the_marker(store, monkeypatch):
    user = _user()
    _session, transport = _client(user, monkeypatch)
    store.down = True
    assert (await _call(transport, "PATCH", f"/scim/v2/Users/{user.id}", json=_patch_inactive())).status_code == 503
    store.down = False

    assert user.is_active is False, "the repeat meets an already inactive user"
    assert (await _call(transport, "PATCH", f"/scim/v2/Users/{user.id}", json=_patch_inactive())).status_code == 200
    assert "alice" in store.epochs


@pytest.mark.asyncio
async def test_repeating_the_reactivation_for_an_already_active_user_queues_the_bump_again(monkeypatch):
    bumped = []

    async def record_bump(org_id):
        bumped.append(org_id)

    monkeypatch.setattr(membership_epoch, "bump_membership_epoch", record_bump)
    user = _user(active=True)  # the first reactivation committed; its epoch bump failed and was never stored
    user.org_id = uuid.uuid4()
    _session, transport = _client(user, monkeypatch)
    patch_active = {"Operations": [{"op": "replace", "path": "active", "value": True}]}

    assert (await _call(transport, "PATCH", f"/scim/v2/Users/{user.id}", json=patch_active)).status_code == 200
    assert bumped == [user.org_id], "the repeat meets an already active user and must still queue the bump"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "PATCH"])
async def test_reactivating_a_user_beyond_the_limit_is_a_scim_409_that_changes_nothing(monkeypatch, method):
    """#24104"""
    user = _user(active=False)
    session, transport = _client(user, monkeypatch)

    async def over_the_limit(self, _user_id):
        raise scim.UserLimitError(5)

    monkeypatch.setattr(provisioning.UserService, "activate_user", over_the_limit)
    rename, activate = _patch_rename_then_inactive()["Operations"]
    patch = {"Operations": [rename, {**activate, "value": True}]}
    body = patch if method == "PATCH" else {**_put_inactive(), "active": True}

    response = await _call(transport, method, f"/scim/v2/Users/{user.id}", json=body)

    assert response.status_code == 409 and "user limit (5 " in response.json()["detail"]["detail"]
    assert user.is_active is False and session.commits == 0
    assert session.profile_writes == []  # the flag comes first: its lock goes before the audit chain's


@pytest.mark.asyncio
@pytest.mark.parametrize("values", [(True, False), (False, True)])
async def test_the_last_active_value_of_a_patch_counts_and_is_applied_once(store, monkeypatch, values):
    """#24104"""
    user = _user()
    session, transport = _client(user, monkeypatch)
    operations = [{"op": "replace", "path": "active", "value": value} for value in values]

    response = await _call(transport, "PATCH", f"/scim/v2/Users/{user.id}", json={"Operations": operations})

    assert response.status_code == 200 and user.is_active is values[-1]
    assert len(session.audits) == 1


@pytest.mark.asyncio
async def test_an_operation_without_a_path_applies_everything_it_names(store, monkeypatch):
    """#24104: the name beside ``active`` was dropped, and the answer said that all was well."""
    user = _user()
    session, transport = _client(user, monkeypatch)
    named = {"active": False, "displayName": "Ada", "emails": [{"value": "ada@example.com"}]}

    response = await _call(
        transport, "PATCH", f"/scim/v2/Users/{user.id}", json={"Operations": [{"op": "replace", "value": named}]}
    )

    assert response.status_code == 200 and user.is_active is False
    assert session.profile_writes == [{"display_name": "Ada"}, {"email": "ada@example.com"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "PATCH"])
async def test_a_flag_sent_as_text_counts_by_what_it_says(store, monkeypatch, method):
    """#24104: "False" is not empty, so it read as true, or the request failed."""
    user = _user()
    _session, transport = _client(user, monkeypatch)
    body = {**_put_inactive(), "active": "False"} if method == "PUT" else _patch_inactive()
    if method == "PATCH":
        body["Operations"][0]["value"] = "False"

    response = await _call(transport, method, f"/scim/v2/Users/{user.id}", json=body)

    assert response.status_code == 200 and user.is_active is False


@pytest.mark.asyncio
async def test_a_failed_commit_writes_no_marker(store, monkeypatch):
    user = _user()
    session, transport = _client(user, monkeypatch)
    session.commit_error = RuntimeError("deferred constraint")
    with pytest.raises(RuntimeError, match="deferred constraint"):
        await _call(transport, "PATCH", f"/scim/v2/Users/{user.id}", json=_patch_inactive())

    assert store.tries == []


@pytest.mark.asyncio
async def test_delete_answers_503_then_a_repeat_finds_the_soft_deleted_user(store, monkeypatch):
    user = _user()
    _session, transport = _client(user, monkeypatch)
    store.down = True
    assert (await _call(transport, "DELETE", f"/scim/v2/Users/{user.id}")).status_code == 503
    assert user.deleted_at is not None
    store.down = False

    assert (await _call(transport, "DELETE", f"/scim/v2/Users/{user.id}")).status_code == 204
    assert "alice" in store.epochs


def _put_inactive():
    return {"userName": "alice", "emails": [{"value": "new@x.io", "primary": True}], "name": {"givenName": "New"},
            "active": False}  # fmt: skip


def _patch_rename_then_inactive():
    return {"Operations": [
        {"op": "replace", "path": "displayName", "value": "Renamed"},
        {"op": "replace", "path": "active", "value": False},
    ]}  # fmt: skip


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
async def test_deprovisioning_the_last_platform_admin_is_a_scim_409(store, monkeypatch, method):
    """#21018: refused with the stable code and no scimType (RFC 7644 3.12 has none), no session revoked, and
    NOTHING else of the request applied: the profile changes of the same PUT/PATCH are never written."""
    user = _user()
    session, transport = _client(user, monkeypatch, last_admin=True)
    body = {"PUT": _put_inactive(), "PATCH": _patch_rename_then_inactive(), "DELETE": None}[method]
    kwargs = {"json": body} if body else {}

    response = await _call(transport, method, f"/scim/v2/Users/{user.id}", **kwargs)

    assert response.status_code == 409
    error = response.json()["detail"]
    assert LAST_PLATFORM_ADMIN_CODE in error["detail"] and "scimType" not in error and error["status"] == "409"
    assert user.is_active is True and user.deleted_at is None and store.tries == []
    assert session.profile_writes == [] and (user.email, user.display_name) == ("a@x.io", "A")
    assert session.audits == ["denied"]  # the refusal is audited, by the real guard
    assert session.commits == 1  # and committed: only that audit row


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "PATCH"])
async def test_a_refusal_that_arises_while_applying_is_a_scim_409_and_commits_nothing(store, monkeypatch, method):
    """#21018: the guard refused after the early check passed (a state change between them); the request's
    changes are rolled back, not committed with the denial row, and the IdP gets the 409, not a 500."""
    user = _user()
    session, transport = _client(user, monkeypatch, last_admin="late")
    body = {"PUT": _put_inactive(), "PATCH": _patch_rename_then_inactive()}[method]

    response = await _call(transport, method, f"/scim/v2/Users/{user.id}", json=body)

    assert response.status_code == 409
    assert LAST_PLATFORM_ADMIN_CODE in response.json()["detail"]["detail"]
    assert session.commits == 0 and session.rollbacks >= 1 and store.tries == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
async def test_a_transient_lock_failure_is_a_scim_503_with_retry_after_not_the_409(store, monkeypatch, method):
    """#21018: the IdP retries a 503; the change was not judged, so nothing of it is applied or audited as denied."""
    user = _user()
    session, transport = _client(user, monkeypatch, last_admin="retry")
    body = {"PUT": _put_inactive(), "PATCH": _patch_rename_then_inactive(), "DELETE": None}[method]
    kwargs = {"json": body} if body else {}

    response = await _call(transport, method, f"/scim/v2/Users/{user.id}", **kwargs)

    assert response.status_code == 503 and int(response.headers["Retry-After"]) >= 1
    error = response.json()["detail"]
    assert LAST_PLATFORM_ADMIN_RETRY_CODE in error["detail"] and error["status"] == "503"
    assert user.is_active is True and user.deleted_at is None and store.tries == []
    assert session.profile_writes == [] and session.audits == ["failure"]


@pytest.mark.asyncio
async def test_a_user_created_inactive_answers_201_when_the_marker_fails(store, monkeypatch):
    """A 503 would send the IdP back to a 409; a new account has no sessions to revoke."""
    user = _user()
    session, transport = _client(user, monkeypatch)

    async def create_user(self, **_fields):
        return user

    monkeypatch.setattr(provisioning.UserService, "create_user", create_user)
    store.down = True
    body = {"userName": "alice", "active": False, "emails": [{"value": "a@x.io", "primary": True}]}
    response = await _call(transport, "POST", "/scim/v2/Users", json=body)

    assert response.status_code == 201 and user.is_active is False
    assert session.commits >= 1, "the create stands"
    assert store.tries == ["alice"] * password_epoch.MEMBERSHIP_EPOCH_BUMP_ATTEMPTS, "run once, not again at scope exit"


@pytest.mark.asyncio
async def test_deprovisioning_answers_a_scim_503_when_the_membership_bump_fails_and_the_change_stands(
    store, bumps, monkeypatch
):
    user = _user()
    user.org_id = uuid.uuid4()
    session, transport = _client(user, monkeypatch)
    bumps.down = True
    response = await _call(transport, "PATCH", f"/scim/v2/Users/{user.id}", json=_patch_inactive())

    assert response.status_code == 503
    assert response.json()["detail"]["detail"] == MEMBERSHIP_INCOMPLETE_MESSAGE
    assert user.is_active is False and session.commits == 1


def _pair(field):
    async def conflict(self, *_args, **_changes):
        raise DuplicateUserError(f"{field} matches several accounts", field=field)

    return conflict


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lookup", "expression", "field"),
    [
        ("get_user_by_username", 'userName eq "BOB"', "username"),
        ("get_user_by_email", 'emails.value eq "BOB@x.io"', "email"),
    ],
)
async def test_a_filter_that_matches_a_case_variant_pair_is_a_scim_409(monkeypatch, lookup, expression, field):
    """#22504: the IdP is told of the conflict in the SCIM error shape, and no account is named in the answer."""
    _session, transport = _client(_user(), monkeypatch)
    monkeypatch.setattr(scim.UserService, lookup, _pair(field))

    response = await _call(transport, "GET", "/scim/v2/Users", params={"filter": expression})

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "schemas": [provisioning.SCIM_ERROR_SCHEMA],
        "detail": f"More than one account would match this {field}",
        "status": "409",
        "scimType": "uniqueness",
    }


@pytest.mark.asyncio
async def test_a_put_that_would_make_a_pair_is_a_scim_409_that_commits_nothing(store, monkeypatch):
    """#22504"""
    session, transport = _client(user := _user(), monkeypatch)
    monkeypatch.setattr(scim.UserService, "update_user", _pair("email"))

    response = await _call(transport, "PUT", f"/scim/v2/Users/{user.id}", json=_put_inactive())

    assert response.status_code == 409 and response.json()["detail"]["scimType"] == "uniqueness"
    assert session.commits == 0 and store.tries == []
