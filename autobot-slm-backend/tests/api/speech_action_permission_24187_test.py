# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: the SLM gives a permission only to a usable administrator account, and forwards nothing otherwise."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import voice_proxy
from autobot_shared.auth import slm_action
from autobot_shared.auth.jwt_core import decode_jwt
from services import speech_action_permission as permission

_SECRET = "a-test-signing-secret-of-enough-length"  # pragma: allowlist secret
_BODY = b'{"choice": "local"}'
_SESSION = {"sub": "ada", "admin": True}


class _Request:
    method, headers = "PUT", {"Content-Type": "application/json"}

    async def body(self) -> bytes:
        return _BODY


def _account(**overrides):
    return SimpleNamespace(**{"is_platform_admin": True, "is_active": True, "deleted_at": None, **overrides})


@pytest.fixture
def world(monkeypatch):
    forwarded = AsyncMock(return_value="answered")
    account = AsyncMock(return_value=_account())
    monkeypatch.setattr(voice_proxy, "forward_to_main_backend", forwarded)
    monkeypatch.setattr(permission, "_slm_account", account)
    monkeypatch.setattr(permission, "settings", SimpleNamespace(secret_key=_SECRET))
    return account, forwarded


def _changes():
    """Every speech route of the proxy that changes something, read from the router."""
    return [
        route
        for route in voice_proxy.router.routes
        if route.include_in_schema and "/speech-" in route.path and route.methods - {"GET"}
    ]


def test_there_are_changing_routes_to_walk():
    assert len(_changes()) >= 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "account",
    [None, _account(is_platform_admin=False), _account(is_active=False), _account(deleted_at="2026-01-01")],
)
async def test_no_other_account_gets_a_permission_and_nothing_is_sent(world, account):
    found, forwarded = world
    found.return_value = account

    for route in _changes():
        with pytest.raises(HTTPException) as refused:
            await route.endpoint(_Request(), _SESSION)
        assert refused.value.status_code == 403, route.path
    forwarded.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_sign_in_without_an_slm_account_is_told_why_and_what_to_do(world):
    found, forwarded = world
    found.return_value = None

    with pytest.raises(HTTPException) as refused:
        await voice_proxy.speech_setup_choice(_Request(), _SESSION)

    assert refused.value.detail == permission.NO_ACCOUNT_DETAIL
    forwarded.assert_not_awaited()


@pytest.mark.asyncio
async def test_each_change_is_sent_with_a_permission_for_its_own_action_and_body(world):
    _found, forwarded = world
    named = {}

    for route in _changes():
        await route.endpoint(_Request(), _SESSION)
        token = forwarded.await_args.kwargs["extra_headers"][slm_action.SLM_ACTION_HEADER]
        act = decode_jwt(token, secret=_SECRET)["act"]
        named[route.path] = slm_action.verify_slm_action(token, _SECRET, action=act, body=_BODY)

    assert len({claims["act"] for claims in named.values()}) == len(named)
    assert {claims["sub"] for claims in named.values()} == {"ada"}


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["database", "secret"])
async def test_without_the_database_or_the_secret_nothing_is_sent(world, monkeypatch, broken):
    found, forwarded = world
    if broken == "database":
        found.side_effect = ConnectionError()
    else:
        monkeypatch.setattr(permission, "settings", SimpleNamespace(secret_key=""))

    with pytest.raises(HTTPException) as refused:
        await voice_proxy.speech_setup_choice(_Request(), _SESSION)

    assert refused.value.status_code == 503
    forwarded.assert_not_awaited()


def test_the_choice_route_declares_the_body_it_passes_on():
    route = next(r for r in voice_proxy.router.routes if r.path.endswith("/speech-setup/choice"))

    assert "choice" in route.openapi_extra["requestBody"]["content"]["application/json"]["schema"]["properties"]


@pytest.mark.parametrize("path", ["/speech-models/download", "/speech-models/stop", "/speech-models/remove"])
def test_the_model_routes_declare_the_body_they_pass_on(path):
    route = next(r for r in voice_proxy.router.routes if r.path.endswith(path))

    assert "model_id" in route.openapi_extra["requestBody"]["content"]["application/json"]["schema"]["properties"]


@pytest.mark.asyncio
async def test_the_server_address_is_asked_for_only_by_who_may_change_it(world):
    found, forwarded = world

    await voice_proxy.speech_setup_server_read(_Request(), _SESSION)
    token = forwarded.await_args.kwargs["extra_headers"][slm_action.SLM_ACTION_HEADER]
    assert decode_jwt(token, secret=_SECRET)["act"] == slm_action.SPEECH_SERVER_READ

    found.return_value = _account(is_platform_admin=False)
    with pytest.raises(HTTPException) as refused:
        await voice_proxy.speech_setup_server_read(_Request(), _SESSION)
    assert refused.value.status_code == 403
    assert forwarded.await_count == 1
