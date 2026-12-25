# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``POST /auth/change-password`` changes the password ``POST /auth/login`` checks (#23797).

Both routes run over a real ``UserService`` on an in-memory database, with the real middleware minting and
resolving the sessions; Redis is a fake that holds the password epoch and the attempt counts.
"""

import asyncio
import datetime
import importlib
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis.aioredis
import httpx
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from sqlalchemy import select

from autobot_shared.auth.jwt_core import encode_jwt, hash_password, verify_password
from autobot_shared.db_session import async_session_scope
from autobot_shared.user_management import password_epoch, user_service_lifecycle
from tests.conftest import load_real_auth_middleware
from tests.helpers._sqlite_test_engine import real_savepoint_session_factory
from user_management.models import AuditLog, Role, User, UserRole

_OLD = "Old-passw0rd-for-tests"  # pragma: allowlist secret
_NEW = "New-passw0rd-for-tests"  # pragma: allowlist secret
_OLD_HASH = hash_password(_OLD)
_REDIS_USERS = (
    "autobot_shared.user_management.password_epoch",
    "autobot_shared.rate_limiter",
    "user_management.middleware.rate_limit",
    "user_management.services.session_service",
)


def _keypair() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return private.decode(), public.decode()


_PRIVATE_KEY, _PUBLIC_KEY = _keypair()


def _middleware(real):
    """The real middleware class, without the start-up work its constructor does."""
    middleware = real.AuthenticationMiddleware.__new__(real.AuthenticationMiddleware)
    middleware.enable_auth = True
    middleware.jwt_private_key, middleware.jwt_public_key, middleware.jwt_kid = _PRIVATE_KEY, _PUBLIC_KEY, "test"
    middleware.jwt_secret = "s" * 32
    middleware.jwt_expiry_hours = 1
    middleware.session_timeout_minutes = 30
    middleware.redis_client = None
    middleware.active_sessions, middleware.failed_attempts = {}, {}
    middleware.security_layer = MagicMock()
    return middleware


@pytest_asyncio.fixture
async def redis(monkeypatch):
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def _client(*_args, **_kwargs):
        return client

    for name in _REDIS_USERS:
        monkeypatch.setattr(importlib.import_module(name), "get_async_redis_client", _client)
    return client


@pytest_asyncio.fixture
async def database():
    tables = [User.__table__, UserRole.__table__, Role.__table__, AuditLog.__table__]
    async for factory in real_savepoint_session_factory(tables):
        yield factory


@pytest_asyncio.fixture
async def app(monkeypatch, database, redis):
    real = load_real_auth_middleware()
    api_auth = importlib.import_module("api.auth")
    middleware = _middleware(real)
    monkeypatch.setattr(real, "get_auth_middleware", lambda: middleware)
    monkeypatch.setattr(real, "verify_internal_api_key", lambda _provided: False)
    monkeypatch.setattr(api_auth, "get_auth_middleware", lambda: middleware)
    monkeypatch.setattr(api_auth, "resolve_human_user", real.resolve_human_user)
    monkeypatch.setattr(api_auth, "db_session_context", lambda: async_session_scope(database))
    application = FastAPI()
    application.include_router(api_auth.router, prefix="/api/auth")
    transport = httpx.ASGITransport(app=application, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield SimpleNamespace(client=client, middleware=middleware, real=real, database=database, redis=redis)


async def _account(app, username: str = "alice", password_hash: str | None = _OLD_HASH) -> uuid.UUID:
    account_id = uuid.uuid4()
    async with app.database() as session, session.begin():
        session.add(
            User(
                id=account_id,
                email=f"{uuid.uuid4().hex}@example.test",
                username=username,
                password_hash=password_hash,
                display_name=username,
                is_platform_admin=False,
                is_active=True,
                is_verified=False,
                mfa_enabled=False,
                preferences={},
            )
        )
    return account_id


async def _stored_hash(app, account_id: uuid.UUID) -> str | None:
    async with app.database() as session:
        return (await session.execute(select(User.password_hash).where(User.id == account_id))).scalar_one()


async def _login(app, password: str, username: str = "alice") -> httpx.Response:
    return await app.client.post("/api/auth/login", json={"username": username, "password": password})


async def _change(app, headers: dict, current: str = _OLD, **extra) -> httpx.Response:
    body = {"current_password": current, "new_password": _NEW, **extra}
    return await app.client.post("/api/auth/change-password", json=body, headers=headers)


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _token(app, username: str = "alice", **claims) -> dict:
    return _bearer(app.middleware.create_jwt_token({"username": username, "role": "user", "email": "", **claims}))


class _TenSecondsAgo(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return super().now(tz) - datetime.timedelta(seconds=10)


async def _earlier_session(app, monkeypatch, username: str = "alice") -> tuple[dict, dict]:
    """Sign in ten seconds ago (the epoch counts whole seconds); returns the JWT and session-id headers."""
    past = SimpleNamespace(datetime=_TenSecondsAgo, timezone=datetime.timezone, timedelta=datetime.timedelta)
    with monkeypatch.context() as clock:
        clock.setattr(app.real, "datetime", past)
        signed_in = (await _login(app, _OLD, username)).json()
    return _bearer(signed_in["token"]), {"X-Session-ID": signed_in["session_id"]}


async def _alive(app, headers: dict) -> bool:
    response = await app.client.get("/api/auth/check", headers=headers)
    return response.status_code == 200 and response.json()["authenticated"]


@pytest.mark.asyncio
@pytest.mark.parametrize("username", ["alice", "jane.doe"])  # a dotted name kept its password in #23759
@pytest.mark.parametrize("by", [0, 1], ids=["jwt", "session"])
async def test_login_accepts_the_new_password_and_refuses_the_old(app, monkeypatch, username, by):
    await _account(app, username)
    headers = (await _earlier_session(app, monkeypatch, username))[by]

    response = await _change(app, headers)

    assert response.status_code == 200
    assert response.json() == {"success": True, "message": "Password changed successfully"}
    assert (await _login(app, _OLD, username)).status_code == 401
    assert (await _login(app, _NEW, username)).status_code == 200


@pytest.mark.asyncio
async def test_every_session_of_the_old_password_ends_and_the_next_login_works(app, monkeypatch):
    await _account(app)
    await _account(app, "bob")
    changing_jwt, changing_session = await _earlier_session(app, monkeypatch)
    other_device, _ = await _earlier_session(app, monkeypatch)
    bystander, _ = await _earlier_session(app, monkeypatch, "bob")

    assert (await _change(app, changing_jwt)).status_code == 200

    for ended in (changing_jwt, changing_session, other_device):
        assert not await _alive(app, ended)
    assert await _alive(app, bystander)
    assert await _alive(app, _bearer((await _login(app, _NEW)).json()["token"]))


@pytest.mark.asyncio
async def test_a_wrong_current_password_is_counted_and_changes_nothing(app, monkeypatch):
    account_id = await _account(app)
    headers, _ = await _earlier_session(app, monkeypatch)

    statuses = [(await _change(app, headers, current="Wrong-passw0rd")).status_code for _ in range(3)]

    assert statuses == [401, 401, 401]
    assert await app.redis.get(f"password_change_attempts:{account_id}") == "3"
    assert (await _change(app, headers)).status_code == 429  # even the right one, once the limit is reached
    assert await _stored_hash(app, account_id) == _OLD_HASH
    assert await _alive(app, headers)
    actions = [c.kwargs["action"] for c in app.middleware.security_layer.audit_log.call_args_list]
    assert actions.count("password_change_failed") == 3 and "password_change_rate_limited" in actions
    assert "password.change" not in actions


@pytest.mark.asyncio
async def test_guesses_sent_at_once_cannot_all_be_checked(app):
    account_id = await _account(app)
    headers = _token(app, user_id=str(account_id))

    responses = await asyncio.gather(*(_change(app, headers, current="Wrong-passw0rd") for _ in range(12)))

    statuses = [r.status_code for r in responses]
    assert statuses.count(401) <= 5 and statuses.count(429) == 12 - statuses.count(401)


@pytest.mark.asyncio
async def test_an_unrecorded_revocation_leaves_the_password_and_answers_503(app, monkeypatch):
    account_id = await _account(app)
    headers, _ = await _earlier_session(app, monkeypatch)
    monkeypatch.setattr(user_service_lifecycle, "set_password_epoch", AsyncMock(return_value=None))

    response = await _change(app, headers)

    assert response.status_code == 503
    assert await _stored_hash(app, account_id) == _OLD_HASH
    assert (await _login(app, _NEW)).status_code == 401
    assert await password_epoch.get_password_epoch("alice") is None


@pytest.mark.asyncio
async def test_the_account_comes_from_the_token_never_from_the_body(app):
    mine = await _account(app)
    theirs = await _account(app, "bob")

    response = await _change(app, _token(app, user_id=str(mine)), user_id=str(theirs), username="bob")

    assert response.status_code == 200
    assert verify_password(_NEW, await _stored_hash(app, mine))
    assert await _stored_hash(app, theirs) == _OLD_HASH


@pytest.mark.asyncio
async def test_a_token_without_a_user_id_is_found_by_its_name(app):
    account_id = await _account(app)

    assert (await _change(app, _token(app))).status_code == 200
    assert verify_password(_NEW, await _stored_hash(app, account_id))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("username", "claims"),
    [("only-in-settings", {}), ("alice", {"user_id": str(uuid.uuid4())}), ("alice", {"user_id": "admin"})],
    ids=["no-account", "account-id-gone", "not-an-account-id"],
)
async def test_a_sign_in_without_an_account_changes_nothing(app, username, claims):
    account_id = await _account(app)

    response = await _change(app, _token(app, username, **claims))

    assert response.status_code == 404
    assert await _stored_hash(app, account_id) == _OLD_HASH


@pytest.mark.asyncio
async def test_a_token_naming_two_subjects_is_refused(app):
    account_id = await _account(app)
    await _account(app, "bob")
    token = encode_jwt(
        {"username": "alice", "sub": "bob"}, private_key=_PRIVATE_KEY, algorithm="RS256", kid="test", expiry_hours=1
    )

    assert (await _change(app, _bearer(token))).status_code == 401
    assert await _stored_hash(app, account_id) == _OLD_HASH


@pytest.mark.asyncio
async def test_an_account_without_a_password_cannot_set_one_here(app):
    account_id = await _account(app, password_hash=None)

    response = await _change(app, _token(app, user_id=str(account_id)), current="anything")

    assert response.status_code == 400
    assert await _stored_hash(app, account_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["development_header", "authentication_off"])
async def test_a_caller_who_did_not_sign_in_is_refused(app, monkeypatch, mode):
    account_id = await _account(app, "admin")
    headers = {}
    if mode == "development_header":
        monkeypatch.setattr(app.real, "config", SimpleNamespace(get=lambda *_args: True))
        headers = {"X-User-Role": "admin"}
    else:
        app.middleware.enable_auth = False

    assert (await _change(app, headers)).status_code == 403
    assert await _stored_hash(app, account_id) == _OLD_HASH
