# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20976: each wake word call goes to its backend route, and a change only with an administrator's permission."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import wake_word_proxy
from autobot_shared.auth import slm_action
from services import speech_action_permission as permission

_SECRET = "a-test-signing-secret-of-enough-length"  # pragma: allowlist secret
_BODY = b'{"wake_word": "computer"}'
_SESSION = {"sub": "ada", "admin": True}
_CHANGES = [
    (wake_word_proxy.proxy_wake_word_add, (), "wake_word/words", slm_action.WAKE_WORD_ADD),
    (
        wake_word_proxy.proxy_wake_word_remove,
        ("hey autobot",),
        "wake_word/words/hey%20autobot",
        slm_action.wake_word_removal("hey autobot"),
    ),
    (wake_word_proxy.proxy_wake_word_settings, (), "wake_word/config", slm_action.WAKE_WORD_CONFIG),
    (wake_word_proxy.proxy_wake_word_on, (), "wake_word/enable", slm_action.WAKE_WORD_ENABLE),
    (wake_word_proxy.proxy_wake_word_off, (), "wake_word/disable", slm_action.WAKE_WORD_DISABLE),
]


class _Request:
    method, headers = "POST", {"Content-Type": "application/json"}

    async def body(self) -> bytes:
        return _BODY


def _account(**overrides):
    return SimpleNamespace(**{"is_platform_admin": True, "is_active": True, "deleted_at": None, **overrides})


@pytest.fixture
def world(monkeypatch):
    forwarded = AsyncMock(return_value="answered")
    account = AsyncMock(return_value=_account())
    monkeypatch.setattr(wake_word_proxy, "forward_to_main_backend", forwarded)
    monkeypatch.setattr(permission, "_slm_account", account)
    monkeypatch.setattr(permission, "settings", SimpleNamespace(secret_key=_SECRET))
    return account, forwarded


def test_every_changing_route_is_walked():
    changing = {r.endpoint for r in wake_word_proxy.router.routes if r.methods - {"GET"}}

    assert changing == {change[0] for change in _CHANGES}


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint,args,api_path,action", _CHANGES)
async def test_a_change_is_sent_with_a_permission_for_exactly_it(world, endpoint, args, api_path, action):
    _found, forwarded = world

    await endpoint(*args, _Request(), _SESSION)

    assert forwarded.await_args.args[1] == api_path
    token = forwarded.await_args.kwargs["extra_headers"][slm_action.SLM_ACTION_HEADER]
    assert slm_action.verify_slm_action(token, _SECRET, action=action, body=_BODY)["sub"] == "ada"


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint,args,api_path,action", _CHANGES)
async def test_an_account_that_is_not_an_administrator_changes_nothing(world, endpoint, args, api_path, action):
    found, forwarded = world
    found.return_value = _account(is_platform_admin=False)

    with pytest.raises(HTTPException) as refused:
        await endpoint(*args, _Request(), _SESSION)

    assert refused.value.status_code == 403
    forwarded.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint,api_path",
    [
        (wake_word_proxy.proxy_wake_words, "wake_word/words"),
        (wake_word_proxy.proxy_wake_word_config, "wake_word/config"),
    ],
)
async def test_a_read_goes_to_its_route(world, endpoint, api_path):
    _found, forwarded = world

    await endpoint(_Request(), _SESSION)

    assert forwarded.await_args.args[1] == api_path
