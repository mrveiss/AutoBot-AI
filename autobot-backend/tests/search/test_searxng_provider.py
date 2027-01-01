# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Offline unit tests for SearXNGSearchProvider (#9022)."""

from __future__ import annotations

import base64

import pytest

import agent_loop.search.searxng_provider as searxng_mod
from agent_loop.search.base import CATEGORY_NEWS
from agent_loop.search.searxng_provider import SearXNGSearchProvider
from tests.search.conftest import FakeHTTPClient, FakeResponse

_SAMPLE = {
    "results": [
        {
            "title": "Result One",
            "url": "https://example.com/1",
            "content": "First snippet",
            "engine": "duckduckgo",
            "publishedDate": "2026-06-01",
        },
        {"title": "Result Two", "url": "https://example.com/2", "content": "Second snippet"},
    ]
}


def _patch_client(monkeypatch, client: FakeHTTPClient) -> None:
    monkeypatch.setattr(searxng_mod, "get_http_client", lambda: client)


@pytest.mark.asyncio
async def test_search_normalizes_results(monkeypatch):
    client = FakeHTTPClient(FakeResponse(json_data=_SAMPLE))
    _patch_client(monkeypatch, client)
    provider = SearXNGSearchProvider(settings={"instance_url": "https://searx.local/"})

    results = await provider.search("python")

    assert [r.url for r in results] == ["https://example.com/1", "https://example.com/2"]
    assert results[0].title == "Result One"
    assert results[0].snippet == "First snippet"
    assert results[0].freshness == "2026-06-01"
    assert results[0].source == "duckduckgo"
    # Trailing slash on instance_url is stripped (no double slash in URL).
    assert client.calls[0]["url"] == "https://searx.local/search"


@pytest.mark.asyncio
async def test_category_maps_to_searxng_categories(monkeypatch):
    client = FakeHTTPClient(FakeResponse(json_data=_SAMPLE))
    _patch_client(monkeypatch, client)
    provider = SearXNGSearchProvider(settings={"instance_url": "https://searx.local"})

    await provider.search("breaking", category=CATEGORY_NEWS)

    assert client.calls[0]["params"]["categories"] == "news"
    assert client.calls[0]["params"]["format"] == "json"


async def _sent_headers(monkeypatch, **credentials) -> dict:
    client = FakeHTTPClient(FakeResponse(json_data=_SAMPLE))
    _patch_client(monkeypatch, client)
    provider = SearXNGSearchProvider(settings={"instance_url": "https://searx.local", **credentials})

    await provider.search("query")

    assert "auth" not in client.calls[0]  # aiohttp's deprecated parameter
    return client.calls[0]["headers"]


@pytest.mark.asyncio
async def test_basic_auth_goes_in_the_authorization_header(monkeypatch):
    headers = await _sent_headers(
        monkeypatch, basic_auth_user="u", basic_auth_pass="p\u00e4"
    )  # pragma: allowlist secret

    assert headers == {"Authorization": "Basic " + base64.b64encode("u:p\u00e4".encode("latin1")).decode("ascii")}


@pytest.mark.asyncio
async def test_token_goes_in_the_authorization_header(monkeypatch):
    assert await _sent_headers(monkeypatch, token="tok123") == {"Authorization": "Bearer tok123"}


@pytest.mark.asyncio
async def test_token_and_basic_auth_together_are_refused_before_sending(monkeypatch):
    client = FakeHTTPClient(FakeResponse(json_data=_SAMPLE))
    _patch_client(monkeypatch, client)
    settings = {"instance_url": "https://searx.local", "basic_auth_user": "u", "token": "tok123"}

    with pytest.raises(ValueError, match="not both"):
        await SearXNGSearchProvider(settings=settings).search("query")

    assert client.calls == []


@pytest.mark.asyncio
async def test_count_limits_results(monkeypatch):
    client = FakeHTTPClient(FakeResponse(json_data=_SAMPLE))
    _patch_client(monkeypatch, client)
    provider = SearXNGSearchProvider(settings={"instance_url": "https://searx.local"})

    results = await provider.search("q", count=1)

    assert len(results) == 1


@pytest.mark.asyncio
async def test_non_200_raises_for_fallback(monkeypatch):
    client = FakeHTTPClient(FakeResponse(status=502, text="bad gateway"))
    _patch_client(monkeypatch, client)
    provider = SearXNGSearchProvider(settings={"instance_url": "https://searx.local"})

    with pytest.raises(RuntimeError):
        await provider.search("q")


@pytest.mark.asyncio
async def test_unconfigured_is_unavailable_and_raises():
    provider = SearXNGSearchProvider(settings={})
    assert await provider.is_available() is False
    with pytest.raises(RuntimeError):
        await provider.search("q")


@pytest.mark.asyncio
async def test_configured_is_available():
    provider = SearXNGSearchProvider(settings={"instance_url": "https://searx.local"})
    assert await provider.is_available() is True


def test_vault_credentials_never_reach_a_caller_supplied_instance(monkeypatch):
    """#22628: system credentials bind only to the system endpoint; a caller's instance gets its own auth."""
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "SEARXNG_TOKEN", "system-token")
    monkeypatch.setitem(vault_mod._hydrated_keys, "SEARXNG_BASIC_AUTH_USER", "system-user")
    bare = SearXNGSearchProvider(settings={"instance_url": "https://other.invalid"})
    own = SearXNGSearchProvider(settings={"instance_url": "https://other.invalid", "token": "caller-token"})

    assert bare._build_headers() == {}
    assert own._build_headers() == {"Authorization": "Bearer caller-token"}


def test_the_system_endpoint_still_reads_the_vault_every_call(monkeypatch):
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "SEARXNG_INSTANCE_URL", "https://searx.invalid/")
    system = SearXNGSearchProvider(
        settings={"instance_url": "https://searx.invalid", "system_endpoint": True, "token": "snapshot"}
    )
    monkeypatch.setitem(vault_mod._hydrated_keys, "SEARXNG_TOKEN", "rotated")

    assert system._build_headers() == {"Authorization": "Bearer rotated"}


def test_the_flag_alone_never_unlocks_the_vault_for_another_host(monkeypatch):
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "SEARXNG_INSTANCE_URL", "https://searx.invalid")
    monkeypatch.setitem(vault_mod._hydrated_keys, "SEARXNG_TOKEN", "system-token")
    monkeypatch.setitem(vault_mod._hydrated_keys, "SEARXNG_BASIC_AUTH_USER", "system-user")
    spoof = SearXNGSearchProvider(settings={"instance_url": "https://other.invalid", "system_endpoint": True})
    own = SearXNGSearchProvider(
        settings={"instance_url": "https://other.invalid", "system_endpoint": True, "token": "caller-token"}
    )

    assert spoof._build_headers() == {}
    assert own._build_headers() == {"Authorization": "Bearer caller-token"}


def test_a_vault_refusal_reading_the_system_url_sends_only_the_callers_creds(monkeypatch):
    import services.provider_key_vault as vault_mod

    real = vault_mod.resolve_provider_key

    def _refuse_only_the_url(name, fallback=""):  # the token stays readable, so a leak would show
        if name == "SEARXNG_INSTANCE_URL":
            raise vault_mod.VaultKeyUnavailableError(name)
        return real(name, fallback)

    monkeypatch.setitem(vault_mod._hydrated_keys, "SEARXNG_TOKEN", "system-token")
    provider = SearXNGSearchProvider(
        settings={"instance_url": "https://searx.invalid", "system_endpoint": True, "token": "caller-token"}
    )
    monkeypatch.setattr(vault_mod, "resolve_provider_key", _refuse_only_the_url)

    assert provider._build_headers() == {"Authorization": "Bearer caller-token"}
