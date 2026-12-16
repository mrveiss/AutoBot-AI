# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM HTTP tool re-checks every redirect hop (#17827) and refuses every credential header (#17662).

The real ``pinned_request_with_redirects`` runs; only the network edge (``aiohttp.ClientSession`` and the
IP-pinning connector) is faked, so the allowlist ``hop_check`` and the hop cap are exercised for real.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import http_client_mcp
from autobot_shared.security.ssrf_guard import CREDENTIAL_HEADERS

ALLOWED = "https://api.github.com/start"
ALLOWED_2 = "https://api.github.com/next"
EVIL = "https://evil.example.com/steal"


def _response(status: int, location: str | None = None, url: str = ALLOWED) -> MagicMock:
    resp = MagicMock()
    resp.status = status
    resp.headers = {"Location": location} if location else {"Content-Length": "2"}
    resp.url = url

    async def _chunks(_size):
        yield b"{}"

    resp.content.iter_chunked = _chunks
    resp.release = AsyncMock()
    return resp


def _fake_session_class(responses: list, calls: list):
    class _Session:
        def __init__(self, *args, **kwargs):
            calls.append({"connector": kwargs.get("connector")})

        async def request(self, method, url, **kwargs):
            calls[-1].update(method=method, url=url, kwargs=kwargs)
            return responses.pop(0)

        async def close(self):
            pass

    return _Session


async def _run(responses: list, url: str = ALLOWED, **kwargs):
    calls: list = []
    with (
        patch("aiohttp.ClientSession", _fake_session_class(responses, calls)),
        patch("autobot_shared.security.ssrf_guard.pinned_connector", AsyncMock(return_value=object())),
        patch("autobot_shared.egress_allowlist.is_internal_origin", AsyncMock(return_value=False)),
    ):
        try:
            return await http_client_mcp.execute_http_request("GET", url, **kwargs), calls
        except HTTPException as exc:
            return exc, calls


@pytest.mark.asyncio
async def test_redirect_to_disallowed_host_is_refused_and_never_requested() -> None:
    result, calls = await _run([_response(302, EVIL), _response(200, url=EVIL)])
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert [c["url"] for c in calls] == [ALLOWED]  # the evil hop never connected


@pytest.mark.asyncio
async def test_redirect_chain_beyond_the_cap_is_refused() -> None:
    hops = http_client_mcp.MAX_REDIRECTS + 1
    result, calls = await _run([_response(302, ALLOWED_2) for _ in range(hops + 1)])
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert len(calls) == hops


@pytest.mark.asyncio
async def test_allowed_redirect_is_followed() -> None:
    result, calls = await _run([_response(302, ALLOWED_2), _response(200, url=ALLOWED_2)])
    assert result["status_code"] == 200
    assert [c["url"] for c in calls] == [ALLOWED, ALLOWED_2]
    assert all(c["kwargs"]["allow_redirects"] is False for c in calls)


@pytest.mark.asyncio
async def test_initial_disallowed_url_is_refused_with_no_request() -> None:
    result, calls = await _run([_response(200, url=EVIL)], url=EVIL)
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert calls == []


@pytest.mark.parametrize("header", sorted(CREDENTIAL_HEADERS))
def test_every_canonical_credential_header_is_refused(header: str) -> None:
    assert http_client_mcp.validate_headers({header: "x"}) is False
    assert http_client_mcp.validate_headers({header.upper(): "x"}) is False


def test_internal_api_key_is_a_credential_header() -> None:
    assert "x-internal-api-key" in http_client_mcp.BLOCKED_HEADERS
    assert http_client_mcp.validate_headers({"X-Internal-API-Key": "k"}) is False


def test_blocked_headers_are_the_canonical_set_not_a_second_list() -> None:
    assert http_client_mcp.BLOCKED_HEADERS == frozenset(CREDENTIAL_HEADERS)


def test_ordinary_headers_still_pass() -> None:
    assert http_client_mcp.validate_headers({"Accept": "application/json", "Idempotency-Key": "1"}) is True
