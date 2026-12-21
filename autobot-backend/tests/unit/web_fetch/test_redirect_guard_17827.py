# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Crawler fetches refuse a redirect to a private address (#17827, same defect class as the HTTP tool).

``robots.txt`` and sitemap URLs are controlled by the crawled site. The REAL ``pinned_request_with_redirects``
and ``resolve_safe_ip`` run over a faked resolver and a faked session, so the second hop must be refused
before it connects.
"""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from services.autoresearch import osint_engine
from testkit.fake_resolver import fake_getaddrinfo
from web_fetch import robots, site_mapper

_PRIVATE = "http://169.254.169.254/latest/meta-data"


def _redirect_to_private() -> MagicMock:
    resp = MagicMock()
    resp.status = 302
    resp.headers = {"Location": _PRIVATE}

    async def _release():
        return None

    resp.release = _release
    return resp


def _fake_session(calls: list):
    class _Session:
        def __init__(self, *args, **kwargs):
            self._connector = kwargs.get("connector")

        async def request(self, method, url, **kwargs):
            calls.append(url)
            return _redirect_to_private()

        async def close(self):
            if self._connector is not None:
                await self._connector.close()

    return _Session


def _guarded(calls: list) -> ExitStack:
    stack = ExitStack()
    stack.enter_context(patch("aiohttp.ClientSession", _fake_session(calls)))
    # The privacy switch refuses every pin whatever the address, which would pass these tests for the wrong
    # reason: pin it off so CI environment drift cannot flip them.
    stack.enter_context(patch("autobot_shared.security.ssrf_guard.external_apis_disabled", lambda: False))
    stack.enter_context(patch("autobot_shared.url_safety.socket.getaddrinfo", fake_getaddrinfo()))
    return stack


@pytest.mark.asyncio
async def test_robots_fetch_does_not_follow_a_redirect_to_a_private_address() -> None:
    calls: list = []
    with _guarded(calls):
        assert await robots._fetch_robots_text("https://example.com") == ""
    assert calls == ["https://example.com/robots.txt"]  # the private hop never connected


@pytest.mark.asyncio
async def test_sitemap_fetch_does_not_follow_a_redirect_to_a_private_address() -> None:
    calls: list = []
    with _guarded(calls):
        assert await site_mapper._fetch_xml("https://example.com/sitemap.xml") is None
    assert calls == ["https://example.com/sitemap.xml"]


@pytest.mark.asyncio
async def test_osint_sweep_client_never_follows_redirects() -> None:
    seen: dict = {}

    class _Client(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)
            super().__init__(*args, **kwargs)

    class _Probe(osint_engine.OSINTSource):
        @property
        def name(self) -> str:
            return "probe"

        async def sweep(self, client):
            return osint_engine.SourceResult(source_name=self.name, data={})

    engine = osint_engine.OSINTEngine()
    engine.register_source(_Probe())
    with patch.object(osint_engine.httpx, "AsyncClient", _Client), patch.object(engine, "_cache_results", AsyncMock()):
        await engine.sweep_all()
    assert seen.get("follow_redirects") is False


@pytest.mark.asyncio
async def test_osint_source_treats_a_redirect_to_a_private_address_as_a_failed_source() -> None:
    handled: list = []

    def _handler(request: httpx.Request) -> httpx.Response:
        handled.append(str(request.url))
        return httpx.Response(302, headers={"Location": _PRIVATE})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler), follow_redirects=False) as client:
        with patch.object(osint_engine, "assert_egress_policy", AsyncMock()):
            result = await osint_engine.GDELTSource().sweep(client)
    assert result.success is False
    assert handled == [osint_engine.GDELTSource._URL]  # the private Location was never requested
