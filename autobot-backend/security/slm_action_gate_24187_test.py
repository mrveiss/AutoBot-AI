# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: a change needs the SLM's permission, taken once, for what it names; no login stands in for it."""

import json
import sys
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from api import speech_setup
from autobot_shared.auth import slm_action
from autobot_shared.auth.jwt_core import encode_jwt
from security import slm_action_gate
from testkit.canonical_gate import no_user_middleware
from tests.conftest import load_real_auth_middleware
from voice_processing.providers import selection

_SECRET = "a-test-signing-secret-of-enough-length"  # pragma: allowlist secret
_KEY = "a-test-internal-key"  # pragma: allowlist secret
_BODY = json.dumps({"choice": "local"}).encode()
_CHOOSE = ("PUT", "/speech-setup/choice")


def _changing_routes() -> list[tuple[str, str]]:
    """Read from the routers, so a route added later is in the test without anyone remembering it."""
    found = []
    for router in (speech_setup.router, speech_setup.models_router):
        for route in router.routes:
            found += [(method, route.path) for method in route.methods - {"GET", "HEAD", "OPTIONS"}]
    return found


class _Spent:
    def __init__(self) -> None:
        self.seen: set[str] = set()

    async def set(self, key, value, *, nx, ex):
        if key in self.seen:
            return None
        self.seen.add(key)
        return True


@pytest.fixture
def backend(monkeypatch):
    """Both routers behind the real login checks, nobody signed in, and a record of what was saved."""
    real = load_real_auth_middleware()
    logins = no_user_middleware()
    monkeypatch.setattr(real, "get_auth_middleware", lambda: logins)
    for check in ("check_admin_permission", "resolve_human_user", "get_current_user"):
        monkeypatch.setattr(sys.modules["auth_middleware"], check, getattr(real, check))
    monkeypatch.setattr(slm_action_gate, "_shared_secret", lambda: _SECRET)
    monkeypatch.setattr(slm_action_gate, "get_async_redis_client", AsyncMock(return_value=_Spent()))
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)
    saved = MagicMock()
    monkeypatch.setattr(selection, "set_recognition_choice", saved)
    monkeypatch.setattr(selection, "recognition_choice", lambda: "local")
    monkeypatch.setattr(selection, "list_available_providers", lambda: [])
    audit = AsyncMock()
    monkeypatch.setattr(speech_setup, "audit_log_from_request", audit)
    app = FastAPI()
    app.include_router(speech_setup.router)
    app.include_router(speech_setup.models_router)
    return app, saved, audit, logins


@asynccontextmanager
async def _client(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


def _headers(token: str | None = None) -> dict:
    headers = {"X-Internal-API-Key": _KEY, "Content-Type": "application/json"}
    if token:
        headers[slm_action.SLM_ACTION_HEADER] = token
    return headers


def _permission(action=slm_action.SPEECH_CHOOSE, body=_BODY) -> str:
    return slm_action.mint_slm_action(_SECRET, subject="admin", action=action, body=body)


def test_there_are_changing_routes_to_walk():
    assert _CHOOSE in _changing_routes() and len(_changing_routes()) >= 3


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), _changing_routes())
async def test_without_a_login_or_a_permission_every_changing_route_refuses(backend, method, path):
    app, saved, _audit, _logins = backend

    async with _client(app) as client:
        answer = await client.request(method, path, content=_BODY, headers=_headers())

    assert answer.status_code in (401, 403), f"{method} {path}: {answer.status_code} {answer.text}"
    saved.assert_not_called()


_ADA = {"username": "ada", "role": "admin", "auth_method": "jwt"}


def _session_token(jti: str = "live") -> str:
    """As the SLM mints a sign-in, whether that sign-in is still live or has since been logged out."""
    return encode_jwt({"sub": "ada", "admin": True, "role": "admin", "jti": jti}, secret=_SECRET, expiry_hours=1)


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), _changing_routes())
@pytest.mark.parametrize("sent", ["session", "logged_out_session", "session_as_permission", "authentication_off"])
async def test_no_login_stands_in_for_the_permission(backend, method, path, sent):
    app, saved, _audit, logins = backend
    logins.get_user_from_request.return_value = (
        {**_ADA, "auth_disabled": True} if sent == "authentication_off" else _ADA
    )
    headers = {"Content-Type": "application/json"}
    if "session" in sent and sent != "session_as_permission":
        headers["Authorization"] = f"Bearer {_session_token(sent)}"
    if sent == "session_as_permission":
        headers[slm_action.SLM_ACTION_HEADER] = _session_token()

    async with _client(app) as client:
        answer = await client.request(method, path, content=_BODY, headers=headers)

    assert answer.status_code == 403, f"{method} {path}: {answer.status_code} {answer.text}"
    saved.assert_not_called()


@pytest.mark.asyncio
async def test_a_permission_is_taken_once_and_the_person_is_audited(backend):
    app, saved, audit, _logins = backend
    token = _permission()

    async with _client(app) as client:
        first = await client.put(_CHOOSE[1], content=_BODY, headers=_headers(token))
        again = await client.put(_CHOOSE[1], content=_BODY, headers=_headers(token))

    assert first.status_code == 200, first.text
    assert (again.status_code, again.json()["detail"]) == (403, slm_action_gate.USED_DETAIL)
    saved.assert_called_once_with("local")
    request = audit.await_args.args[0]
    assert request.state.audit_principal["username"] == "slm:admin"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "token",
    [
        _permission(body=b'{"choice":"deepgram"}'),
        _permission(action=slm_action.SPEECH_MODEL_STOP),
    ],
)
async def test_a_permission_for_another_body_or_action_is_refused(backend, token):
    app, saved, _audit, _logins = backend

    async with _client(app) as client:
        answer = await client.put(_CHOOSE[1], content=_BODY, headers=_headers(token))

    assert answer.status_code == 403
    saved.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["_shared_secret", "get_async_redis_client"])
async def test_without_the_secret_or_the_store_nothing_is_admitted(backend, monkeypatch, missing):
    app, saved, _audit, _logins = backend
    absent = (lambda: None) if missing == "_shared_secret" else AsyncMock(side_effect=ConnectionError())
    monkeypatch.setattr(slm_action_gate, missing, absent)

    async with _client(app) as client:
        answer = await client.put(_CHOOSE[1], content=_BODY, headers=_headers(_permission()))

    assert answer.status_code == 503
    saved.assert_not_called()
