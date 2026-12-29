# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat's run token reaches no internal destination through the HTTP client bridge (#22474).

The real router, admin gate and guarded fetch run; the network edge (``aiohttp.ClientSession``, the resolver),
the account and record stores and the rate limiter are stubbed.
"""

from __future__ import annotations

import importlib
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI

from services.mcp_tool_routes import run_agent_id, run_task_id
from services.run_jwt import mint_run_jwt
from testkit.fake_resolver import fake_getaddrinfo
from tests.conftest import load_real_auth_middleware

bridge = importlib.import_module("api.http_client_mcp")

CHAT_USER = "11111111-1111-1111-1111-111111111111"
LOOPBACK = "http://127.0.0.1:8001/x"
PUBLIC = "https://httpbin.org/start"
LISTED_INTERNAL = "https://api.github.com/next"  # public address, but named on the internal-origin list
INTERNAL_ORIGINS = frozenset({"http://127.0.0.1:8001", "https://api.github.com:443"})
METHODS = ["get", "head", "post", "put", "patch", "delete"]


def _response(status: int, location: str | None) -> MagicMock:
    reply = MagicMock(status=status, url="https://httpbin.org/", release=AsyncMock())
    reply.headers = {"Location": location} if location else {}

    async def _chunks(_size):
        yield b"{}"

    reply.content.iter_chunked = _chunks
    return reply


def _session_class(replies: list, sent: list):
    class _Session:
        def __init__(self, *_args, **_kwargs):
            pass

        async def request(self, _method, url, **_kwargs):
            sent.append(url)
            return replies.pop(0)

        async def close(self):
            return None

    return _Session


async def _is_internal(url: str) -> bool:
    return url.startswith("http://127.0.0.1:8001")


async def _call(method: str, url: str, *, chat: bool, replies: list, auth_off: bool = False) -> tuple[int, list]:
    """POST the tool's route as a chat (run token) or as a signed-in administrator; return status and requests.

    *auth_off*: the real gate over a middleware that names an administrator for every request.
    """
    sent: list = []
    real = load_real_auth_middleware()
    app = FastAPI()
    app.include_router(bridge.router, prefix="/api/http_client")
    app.dependency_overrides[bridge.check_admin_permission] = real.check_admin_permission if chat else lambda: True
    token = mint_run_jwt(
        "r1",
        run_task_id(f"http_{method}"),
        run_agent_id("http_client_mcp"),
        "default",
        ["task:read"],
        user_id=CHAT_USER,
        user_role="admin",
    )
    real_client = httpx.AsyncClient  # the fake session replaces aiohttp's only
    person = {"role": "admin", "username": "dev"} if auth_off else None
    with ExitStack() as stack:
        for target, value in {
            "aiohttp.ClientSession": _session_class(replies, sent),
            "autobot_shared.egress_allowlist.is_internal_origin": _is_internal,
            "api.http_client_mcp_fetch.internal_origins": AsyncMock(return_value=INTERNAL_ORIGINS),
            "api.http_client_mcp_fetch.get_http_client": MagicMock(
                return_value=MagicMock(increment_active=AsyncMock(), decrement_active=AsyncMock())
            ),
            "autobot_shared.security.ssrf_guard.external_apis_disabled": lambda: False,
            "autobot_shared.url_safety.socket.getaddrinfo": fake_getaddrinfo({}, "140.82.112.5"),
            "services.mcp_admin_access.current_role_of": AsyncMock(return_value="admin"),
            "services.mcp_admin_access.record_committed": AsyncMock(return_value=True),
            "services.run_jwt._is_denied": AsyncMock(return_value=False),
        }.items():
            stack.enter_context(patch(target, value))
        stack.enter_context(patch.object(bridge._rate_limiter, "acquire_window", AsyncMock(return_value=True)))
        stack.enter_context(
            patch.object(real, "get_auth_middleware", lambda: SimpleNamespace(get_user_from_request=lambda _r: person))
        )
        async with real_client(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {token}"} if chat else {}
            reply = await client.post(f"/api/http_client/mcp/{method}", json={"url": url}, headers=headers)
    return reply.status_code, sent


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("RUN_JWT_SECRET", "x" * 48)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("url", [LOOPBACK, LISTED_INTERNAL], ids=["loopback", "internal-origin-list"])
async def test_a_chat_reaches_no_internal_destination(method: str, url: str) -> None:
    assert await _call(method, url, chat=True, replies=[_response(200, None)]) == (403, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [LOOPBACK, LISTED_INTERNAL], ids=["loopback", "internal-origin-list"])
async def test_a_chat_is_not_redirected_to_an_internal_destination(target: str) -> None:
    replies = [_response(302, target), _response(200, None)]

    assert await _call("get", PUBLIC, chat=True, replies=replies) == (403, [PUBLIC])


@pytest.mark.asyncio
async def test_a_chat_still_reaches_a_public_destination() -> None:
    assert await _call("get", PUBLIC, chat=True, replies=[_response(200, None)]) == (200, [PUBLIC])


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [LOOPBACK, LISTED_INTERNAL], ids=["loopback", "internal-origin-list"])
async def test_with_authentication_off_a_chat_still_reaches_no_internal_destination(url: str) -> None:
    assert await _call("get", url, chat=True, replies=[_response(200, None)], auth_off=True) == (403, [])


@pytest.mark.asyncio
async def test_a_bearer_token_that_does_not_validate_is_refused_with_authentication_off() -> None:
    verifier = SimpleNamespace(verify_jwt_token=lambda _token: None)
    with (
        patch(f"{__name__}.mint_run_jwt", return_value="not-a-token"),
        patch("auth_middleware.get_auth_middleware", return_value=verifier, create=True),
    ):
        assert await _call("get", PUBLIC, chat=True, replies=[_response(200, None)], auth_off=True) == (401, [])


@pytest.mark.asyncio
async def test_a_signed_in_administrator_keeps_the_internal_destination() -> None:
    assert await _call("get", LOOPBACK, chat=False, replies=[_response(200, None)]) == (200, [LOOPBACK])
