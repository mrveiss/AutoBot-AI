# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20976: what the SLM's speech page may do to the wake word settings with the service key."""

import json
import sys
from unittest.mock import AsyncMock

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import auth_service_opt_in
from api.wake_word import router
from auth_middleware import check_admin_permission
from autobot_shared.auth import slm_action
from security import slm_action_gate
from services import wake_word_store
from services.wake_word_service import reset_wake_word_detector
from testkit.canonical_gate import no_user_middleware
from tests.conftest import load_real_auth_middleware

_SECRET = "a-test-signing-secret-of-enough-length"  # pragma: allowlist secret
_KEY = "a-test-internal-key"  # pragma: allowlist secret
_WORD = json.dumps({"wake_word": "computer"}).encode()
_CHANGES = [
    ("POST", "/words", _WORD, slm_action.WAKE_WORD_ADD),
    ("DELETE", "/words/autobot", b"", slm_action.wake_word_removal("autobot")),
    ("PUT", "/config", b'{"cooldown_seconds": 3}', slm_action.WAKE_WORD_CONFIG),
    ("POST", "/enable", b"", slm_action.WAKE_WORD_ENABLE),
    ("POST", "/disable", b"", slm_action.WAKE_WORD_DISABLE),
]


class _Spent:
    def __init__(self) -> None:
        self.seen: set[str] = set()

    async def set(self, key, value, *, nx, ex):
        if key in self.seen:
            return None
        self.seen.add(key)
        return True


@pytest.fixture
def app(monkeypatch):
    """The router behind the real login checks, nobody signed in, an empty settings store."""
    real = load_real_auth_middleware()
    logins = no_user_middleware()
    monkeypatch.setattr(real, "get_auth_middleware", lambda: logins)
    for check in ("check_admin_permission", "resolve_human_user", "get_current_user"):
        monkeypatch.setattr(sys.modules["auth_middleware"], check, getattr(real, check))
    monkeypatch.setattr(slm_action_gate, "_shared_secret", lambda: _SECRET)
    monkeypatch.setattr(slm_action_gate, "get_async_redis_client", AsyncMock(return_value=_Spent()))
    monkeypatch.setattr(auth_service_opt_in, "_audit_admission", AsyncMock(return_value=True))
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)
    server = fakeredis.FakeServer()

    async def _client():
        return fakeredis.aioredis.FakeRedis(server=server)

    monkeypatch.setattr(wake_word_store, "_STORE", wake_word_store.WakeWordStore(_client))
    built = FastAPI()
    built.include_router(router)
    built.dependency_overrides[check_admin_permission] = real.check_admin_permission
    reset_wake_word_detector()
    yield built
    reset_wake_word_detector()


async def _call(app, method, path, body=b"", token=None):
    headers = {"X-Internal-API-Key": _KEY, "Content-Type": "application/json"}
    if token:
        headers[slm_action.SLM_ACTION_HEADER] = token
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, content=body, headers=headers)


def _permission(action, body) -> str:
    return slm_action.mint_slm_action(_SECRET, subject="ada", action=action, body=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/words", "/config"])
async def test_the_service_key_reads_the_words_and_the_configuration(app, path):
    answer = await _call(app, "GET", path)

    assert answer.status_code == 200, answer.text


@pytest.mark.asyncio
async def test_the_service_key_reads_nothing_else(app):
    answer = await _call(app, "GET", "/stats")

    assert answer.status_code in (401, 403), answer.text


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body,action", _CHANGES)
async def test_the_service_key_alone_changes_nothing(app, method, path, body, action):
    answer = await _call(app, method, path, body)

    assert answer.status_code in (401, 403), answer.text


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body,action", _CHANGES)
async def test_a_permission_for_the_change_makes_it(app, method, path, body, action):
    answer = await _call(app, method, path, body, _permission(action, body))

    assert answer.status_code == 200, answer.text


@pytest.mark.asyncio
async def test_a_permission_to_remove_one_word_does_not_remove_another(app):
    token = _permission(slm_action.wake_word_removal("autobot"), b"")

    answer = await _call(app, "DELETE", "/words/ok%20autobot", token=token)

    assert answer.status_code == 403, answer.text
    assert "ok autobot" in (await _call(app, "GET", "/words")).json()["wake_words"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [b'{"confidence_threshold": 1.5}', b'{"confidence_threshold": -0.1}', b'{"cooldown_seconds": -1}']
)
async def test_a_number_out_of_range_is_refused_and_not_saved(app, body):
    before = (await _call(app, "GET", "/config")).json()

    answer = await _call(app, "PUT", "/config", body, _permission(slm_action.WAKE_WORD_CONFIG, body))

    assert answer.status_code == 422, answer.text
    assert (await _call(app, "GET", "/config")).json() == before
