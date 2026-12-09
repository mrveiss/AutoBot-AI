# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AUTOBOT_DISABLE_EXTERNAL_APIS on every egress path: one resolution decides, no path skips it (#19822)."""

import socket

import pytest

from autobot_shared import egress_allowlist as al
from autobot_shared.http_client_manager import HTTPClientManager
from autobot_shared.http_egress_guard import EgressBlockedError, _assert_egress_allowed, external_apis_disabled
from autobot_shared.security import ssrf_guard
from autobot_shared.security.ssrf_guard import SSRFError, fetch_safe_url, pinned_request_with_redirects

PUBLIC_IP = "93.184.216.34"
PRIVATE_IP = "10.20.30.40"
METADATA_IP = "169.254.169.254"


@pytest.fixture(autouse=True)
def _switch_on(monkeypatch):
    monkeypatch.setenv("AUTOBOT_DISABLE_EXTERNAL_APIS", "true")
    monkeypatch.setattr(al, "_ssot_service_urls", lambda: [])
    al.reset_internal_origin_state()
    yield
    al.reset_internal_origin_state()


def _answers(monkeypatch, *ips):
    """getaddrinfo returns one address per call, in order; the returned list records every call."""
    calls: list = []

    def fake(*a, **k):
        ip = ips[min(len(calls), len(ips) - 1)]
        calls.append(a)
        return [(socket.AF_INET, 0, 0, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return calls


@pytest.mark.asyncio
async def test_rebinding_public_then_private_is_refused_with_one_resolution(monkeypatch):
    calls = _answers(monkeypatch, PUBLIC_IP, PRIVATE_IP)
    with pytest.raises(EgressBlockedError, match="AUTOBOT_DISABLE_EXTERNAL_APIS"):
        await _assert_egress_allowed("http://rebind.example.test/x", allow_private=True)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_rebinding_hard_blocked_then_public_is_refused_with_one_resolution(monkeypatch):
    calls = _answers(monkeypatch, METADATA_IP, PUBLIC_IP)
    with pytest.raises(EgressBlockedError):
        await _assert_egress_allowed("http://rebind.example.test/x", allow_private=True)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_rebinding_private_then_public_is_judged_by_the_first_answer_only(monkeypatch):
    """The second answer is never consulted: the one resolution (private) decides, exactly one lookup."""
    calls = _answers(monkeypatch, PRIVATE_IP, PUBLIC_IP)
    await _assert_egress_allowed("http://rebind.example.test/x", allow_private=True)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_switch_on_private_without_allow_private_is_refused(monkeypatch):
    _answers(monkeypatch, PRIVATE_IP)
    with pytest.raises(EgressBlockedError):
        await _assert_egress_allowed("http://nas.example.test/x", allow_private=False)


def test_reader_is_the_single_definition():
    assert external_apis_disabled() is True
    assert not hasattr(ssrf_guard, "_external_apis_disabled")


@pytest.mark.asyncio
async def test_fetch_safe_url_refuses_a_public_target(monkeypatch):
    _answers(monkeypatch, PUBLIC_IP)
    with pytest.raises(SSRFError, match="AUTOBOT_DISABLE_EXTERNAL_APIS"):
        await fetch_safe_url("https://api.example.test/v1")


@pytest.mark.asyncio
async def test_pinned_request_with_redirects_refuses_a_public_target(monkeypatch):
    _answers(monkeypatch, PUBLIC_IP)
    with pytest.raises(SSRFError, match="AUTOBOT_DISABLE_EXTERNAL_APIS"):
        async with pinned_request_with_redirects("GET", "https://api.example.test/v1"):
            pytest.fail("a request was issued")


@pytest.mark.asyncio
async def test_pinned_request_refuses_each_redirect_hop(monkeypatch):
    """Hop 1 passes (switch checked per hop); the redirect hop is refused by the same reader."""
    monkeypatch.delenv("AUTOBOT_DISABLE_EXTERNAL_APIS")
    hops = []

    async def connector(url):
        hops.append(url)
        if len(hops) == 2:
            monkeypatch.setenv("AUTOBOT_DISABLE_EXTERNAL_APIS", "true")
        return await real(url)

    real = ssrf_guard.pinned_connector
    _answers(monkeypatch, PUBLIC_IP)
    monkeypatch.setattr(ssrf_guard, "pinned_connector", connector)

    class _Resp:
        status = 302
        headers = {"Location": "https://other.example.test/"}

        async def release(self):
            return None

    class _Session:
        def __init__(self, *a, **k):
            pass

        async def request(self, *a, **k):
            return _Resp()

        async def close(self):
            return None

    monkeypatch.setattr(ssrf_guard.aiohttp, "ClientSession", _Session)
    with pytest.raises(SSRFError, match="AUTOBOT_DISABLE_EXTERNAL_APIS"):
        async with pinned_request_with_redirects("GET", "https://api.example.test/v1"):
            pytest.fail("terminal response reached")
    assert len(hops) == 2


@pytest.mark.asyncio
async def test_unguarded_client_request_refuses_a_public_destination(monkeypatch):
    _answers(monkeypatch, PUBLIC_IP)
    with pytest.raises(EgressBlockedError, match="AUTOBOT_DISABLE_EXTERNAL_APIS"):
        await HTTPClientManager().request("GET", "https://api.example.test/v1")


@pytest.mark.asyncio
async def test_unguarded_client_request_keeps_a_private_destination(monkeypatch):
    from autobot_shared.http_egress_guard import assert_switch_allows

    _answers(monkeypatch, PRIVATE_IP)
    await assert_switch_allows("http://slm.example.test:8000/health")


@pytest.mark.asyncio
async def test_unguarded_client_request_does_not_follow_redirects_while_the_switch_is_on(monkeypatch):
    """An internal first hop that 302s to a public URL must not be followed (#19822)."""
    _answers(monkeypatch, PRIVATE_IP)
    seen: dict = {}

    class _Session:
        async def request(self, method, url, **kwargs):
            seen.update(kwargs)
            return object()

    manager = HTTPClientManager()

    async def _session():
        return _Session()

    monkeypatch.setattr(manager, "get_session", _session)
    await manager.request("GET", "http://slm.example.test:8000/x", allow_redirects=True)
    assert seen["allow_redirects"] is False
