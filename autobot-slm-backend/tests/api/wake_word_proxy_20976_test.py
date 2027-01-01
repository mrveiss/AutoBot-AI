# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20976: each wake word call goes to its backend route, and a change only with an administrator's permission."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import wake_word_proxy
from autobot_shared.auth import slm_action
from services import speech_action_permission as permission
from services.auth import get_current_user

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


_HTTP_CALLS = [
    ("GET", "words", "wake_word/words"),
    ("POST", "words", "wake_word/words"),
    ("DELETE", "words/hey%20autobot", "wake_word/words/hey%20autobot"),
    ("GET", "config", "wake_word/config"),
    ("PUT", "config", "wake_word/config"),
    ("POST", "enable", "wake_word/enable"),
    ("POST", "disable", "wake_word/disable"),
]


def _mount_in_main() -> dict[str, str]:
    """The keywords of ``main.py``'s ``app.include_router(wake_word_proxy_router, ...)``, as source."""
    source = (Path(__file__).resolve().parents[2] / "main.py").read_text(encoding="utf-8")
    assert "from api.wake_word_proxy import router as wake_word_proxy_router" in source
    mounts = [
        {keyword.arg: ast.unparse(keyword.value) for keyword in node.keywords}
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "app.include_router"
        and [ast.unparse(arg) for arg in node.args] == ["wake_word_proxy_router"]
    ]
    assert len(mounts) == 1, "main.py does not mount the wake word router exactly once"
    return mounts[0]


@pytest.mark.parametrize("method,path,api_path", _HTTP_CALLS)
def test_each_path_reaches_its_backend_route_on_an_app_mounted_as_main_does(world, method, path, api_path):
    _found, forwarded = world
    mount = _mount_in_main()
    assert mount["dependencies"] == "_SM"
    app = FastAPI()
    app.include_router(wake_word_proxy.router, prefix=ast.literal_eval(mount["prefix"]))
    app.dependency_overrides[get_current_user] = lambda: _SESSION

    reply = TestClient(app).request(method, f"/api/wake_word/{path}", content=_BODY)

    assert reply.status_code == 200
    assert forwarded.await_args.args[1] == api_path
