# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM HTTP tool re-checks every redirect hop (#17827) and refuses every credential header (#17662).

The real ``pinned_request_with_redirects`` runs; only the network edge (``aiohttp.ClientSession`` and the
IP-pinning connector) is faked, so the allowlist ``hop_check`` and the hop cap are exercised for real.
"""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlparse

import pytest
from fastapi import HTTPException

from api import http_client_mcp
from autobot_shared.security.ssrf_guard import CREDENTIAL_HEADERS
from testkit.fake_resolver import fake_getaddrinfo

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


_PUBLIC_IP = "140.82.112.5"
# an allowlisted name that resolves to cloud metadata, and the name every resolver maps to loopback
_DNS = {"raw.githubusercontent.com": "169.254.169.254", "localhost": "127.0.0.1"}
INTERNAL = "http://127.0.0.1:8001/start"  # allowlisted by the tool; "internal" only when a test says so


def _fake_session_class(responses: list, calls: list):
    class _Session:
        def __init__(self, *args, **kwargs):
            self._connector = kwargs.get("connector")
            calls.append({"connector": self._connector})

        async def request(self, method, url, **kwargs):
            calls[-1].update(method=method, url=url, kwargs=kwargs)
            return responses.pop(0)

        async def close(self):
            if self._connector is not None:
                await self._connector.close()

    return _Session


_getaddrinfo = fake_getaddrinfo(_DNS, _PUBLIC_IP)


async def _run(
    responses: list, url: str = ALLOWED, *, method: str = "GET", real_pin: bool = False, internal: tuple = (), **kwargs
):
    """Run the tool. ``real_pin`` keeps the REAL pinned_connector/resolve_safe_ip over a faked resolver."""
    calls: list = []
    manager = MagicMock(increment_active=AsyncMock(), decrement_active=AsyncMock())

    async def _is_internal(candidate: str) -> bool:
        parsed = urlparse(candidate)
        return f"{parsed.scheme}://{parsed.netloc}" in internal

    with ExitStack() as stack:
        stack.enter_context(patch("aiohttp.ClientSession", _fake_session_class(responses, calls)))
        stack.enter_context(patch("autobot_shared.egress_allowlist.is_internal_origin", _is_internal))
        stack.enter_context(patch("api.http_client_mcp_fetch.get_http_client", return_value=manager))
        if real_pin:
            # The privacy switch refuses EVERY pin, so the refusal reason asserted below would be the wrong one.
            stack.enter_context(patch("autobot_shared.security.ssrf_guard.external_apis_disabled", lambda: False))
            stack.enter_context(patch("autobot_shared.url_safety.socket.getaddrinfo", _getaddrinfo))
        else:
            stack.enter_context(
                patch("autobot_shared.security.ssrf_guard.pinned_connector", AsyncMock(return_value=None))
            )
        try:
            result = await http_client_mcp.execute_http_request(method, url, **kwargs)
        except HTTPException as exc:
            result = exc
    return result, calls, manager


@pytest.mark.asyncio
async def test_redirect_to_disallowed_host_is_refused_and_never_requested() -> None:
    result, calls, _ = await _run([_response(302, EVIL), _response(200, url=EVIL)])
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert [c["url"] for c in calls] == [ALLOWED]  # the evil hop never connected


@pytest.mark.asyncio
async def test_redirect_chain_beyond_the_cap_is_refused() -> None:
    hops = http_client_mcp.MAX_REDIRECTS + 1
    result, calls, _ = await _run([_response(302, ALLOWED_2) for _ in range(hops + 1)])
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert len(calls) == hops


@pytest.mark.asyncio
async def test_allowed_redirect_is_followed() -> None:
    result, calls, _ = await _run([_response(302, ALLOWED_2), _response(200, url=ALLOWED_2)])
    assert result["status_code"] == 200
    assert [c["url"] for c in calls] == [ALLOWED, ALLOWED_2]
    assert all(c["kwargs"]["allow_redirects"] is False for c in calls)


@pytest.mark.asyncio
async def test_initial_disallowed_url_is_refused_with_no_request() -> None:
    result, calls, _ = await _run([_response(200, url=EVIL)], url=EVIL)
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


_NON_PUBLIC = "resolves to a non-public address"  # url_safety.resolve_safe_ip_async's refusal reason


def _assert_refused_as_non_public(logged: MagicMock, address: str) -> None:
    """The 403 detail is deliberately generic; the SSRFError cause is logged, so assert the reason there."""
    reasons = [str(c.args[1]) for c in logged.call_args_list if len(c.args) > 1 and "SSRF guard" in str(c.args[0])]
    assert any(_NON_PUBLIC in r and address in r for r in reasons), reasons


# ---- #17827 AC2: the REAL pin refuses an allowlisted name that resolves to cloud metadata -----------------


@pytest.mark.asyncio
async def test_allowlisted_host_redirecting_to_metadata_address_is_refused_by_the_real_pin() -> None:
    hop2 = "https://raw.githubusercontent.com/x"  # on the allowlist, but DNS answers 169.254.169.254
    with patch.object(http_client_mcp.logger, "warning") as logged:
        result, calls, _ = await _run([_response(302, hop2), _response(200, url=hop2)], real_pin=True)
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert [c["url"] for c in calls] == [ALLOWED]  # hop 2 never connected
    _assert_refused_as_non_public(logged, "169.254.169.254")


@pytest.mark.asyncio
async def test_redirect_to_a_loopback_literal_is_refused_by_the_real_pin() -> None:
    with patch.object(http_client_mcp.logger, "warning") as logged:
        result, calls, _ = await _run([_response(302, "http://127.0.0.1/x"), _response(200)], real_pin=True)
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert len(calls) == 1
    _assert_refused_as_non_public(logged, "127.0.0.1")


# ---- trust_internal: only a chain that STARTS internal may stay unpinned ---------------------------------


@pytest.mark.asyncio
async def test_an_internal_start_may_reach_an_internal_hop_unpinned() -> None:
    internal = ("http://127.0.0.1:8001", "http://localhost:8002")
    hop2 = "http://localhost:8002/next"
    result, calls, _ = await _run(
        [_response(302, hop2), _response(200, url=hop2)], url=INTERNAL, real_pin=True, internal=internal
    )
    assert not isinstance(result, HTTPException) and result["status_code"] == 200
    assert [c["connector"] for c in calls] == [None, None]  # no pin: private origins, trusted from the start


@pytest.mark.asyncio
async def test_trust_ends_at_the_first_public_hop_so_internal_public_internal_is_refused() -> None:
    internal = ("http://127.0.0.1:8001", "http://localhost:8002")
    hops = [_response(302, ALLOWED_2), _response(302, "http://localhost:8002/back"), _response(200)]
    with patch.object(http_client_mcp.logger, "warning") as logged:
        result, calls, _ = await _run(hops, url=INTERNAL, real_pin=True, internal=internal)
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert [c["url"] for c in calls] == [INTERNAL, ALLOWED_2]  # the return to an internal origin never connected
    assert calls[0]["connector"] is None and calls[1]["connector"] is not None
    _assert_refused_as_non_public(logged, "127.0.0.1")


@pytest.mark.asyncio
async def test_a_public_start_redirecting_to_an_internal_origin_is_pinned_and_refused() -> None:
    internal = ("http://127.0.0.1:8001",)
    hop2 = "http://127.0.0.1:8001/start"  # on the tool allowlist AND internal, but the chain started public
    with patch.object(http_client_mcp.logger, "warning") as logged:
        result, calls, _ = await _run(
            [_response(302, hop2), _response(200, url=hop2)], real_pin=True, internal=internal
        )
    assert isinstance(result, HTTPException) and result.status_code == 403
    assert len(calls) == 1
    _assert_refused_as_non_public(logged, "127.0.0.1")


# ---- the body rides only hops that keep the method ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 302, 303])
async def test_body_is_dropped_when_a_post_redirect_becomes_a_get(status: int) -> None:
    result, calls, _ = await _run(
        [_response(status, ALLOWED_2), _response(200, url=ALLOWED_2)], method="POST", json_body={"a": 1}
    )
    assert calls[0]["method"] == "POST" and calls[0]["kwargs"]["json"] == {"a": 1}
    assert calls[1]["method"] == "GET" and "json" not in calls[1]["kwargs"] and "data" not in calls[1]["kwargs"]


@pytest.mark.asyncio
async def test_form_body_is_dropped_on_a_303_and_kept_on_a_307() -> None:
    _, calls, _ = await _run([_response(303, ALLOWED_2), _response(200)], method="POST", form_data={"k": "v"})
    assert "data" not in calls[1]["kwargs"]
    _, calls, _ = await _run([_response(307, ALLOWED_2), _response(200)], method="POST", form_data={"k": "v"})
    assert calls[1]["method"] == "POST" and calls[1]["kwargs"]["data"] == {"k": "v"}


# ---- params / URL encoding -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_params_are_merged_into_the_url_that_is_connected() -> None:
    _, calls, _ = await _run([_response(200)], params={"q": "a b"})
    assert calls[0]["url"].startswith(ALLOWED + "?") and "q=a" in calls[0]["url"]


@pytest.mark.asyncio
async def test_an_already_quoted_url_is_not_requoted_when_params_are_merged() -> None:
    _, calls, _ = await _run([_response(200)], url="https://api.github.com/a%2Fb%20c", params={"q": "1"})
    assert calls[0]["url"] == "https://api.github.com/a%2Fb%20c?q=1"


# ---- #12119: the in-flight counter brackets the whole request -------------------------------------------------


@pytest.mark.asyncio
async def test_the_inflight_counter_is_held_and_released_on_success_and_on_refusal() -> None:
    _, _, manager = await _run([_response(200)])
    manager.increment_active.assert_awaited_once()
    manager.decrement_active.assert_awaited_once()
    result, _, manager = await _run([_response(302, EVIL)])
    assert isinstance(result, HTTPException)
    manager.increment_active.assert_awaited_once()
    manager.decrement_active.assert_awaited_once()
