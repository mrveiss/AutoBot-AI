# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Registry selection + graceful-fallback tests (#9022/#9023)."""

from __future__ import annotations

from typing import List, Optional

import pytest

from agent_loop.search.base import SearchResult, WebSearchProvider
from agent_loop.search.registry import SearchProviderRegistry


class _StubProvider(WebSearchProvider):
    """Configurable stub: available flag, fixed results, or raises."""

    filters_adult_content = True

    def __init__(self, name: str, *, available: bool = True, results=None, raises: bool = False) -> None:
        super().__init__()
        self.provider_name = name
        self._available = available
        self._results = results if results is not None else []
        self._raises = raises
        self.search_calls = 0

    async def is_available(self) -> bool:
        return self._available

    async def search(self, query: str, *, category: Optional[str] = None, count: int = 10) -> List[SearchResult]:
        self.search_calls += 1
        if self._raises:
            raise RuntimeError(f"{self.provider_name} boom")
        return list(self._results)


def _result(url: str) -> SearchResult:
    return SearchResult(title=url, url=url, snippet="s")


@pytest.mark.asyncio
async def test_empty_registry_returns_no_results():
    registry = SearchProviderRegistry()
    assert await registry.search("q") == []


@pytest.mark.asyncio
async def test_preferred_provider_selected():
    primary = _StubProvider("brave", results=[_result("https://b/1")])
    secondary = _StubProvider("searxng", results=[_result("https://s/1")])
    registry = SearchProviderRegistry()
    registry.register(primary)
    registry.register(secondary)

    results = await registry.search("q", provider="searxng")

    assert results[0].url == "https://s/1"
    assert secondary.search_calls == 1
    assert primary.search_calls == 0


@pytest.mark.asyncio
async def test_fallback_on_provider_error():
    failing = _StubProvider("brave", raises=True)
    backup = _StubProvider("searxng", results=[_result("https://s/1")])
    registry = SearchProviderRegistry()
    registry.register(failing)
    registry.register(backup)

    results = await registry.search("q")

    assert results[0].url == "https://s/1"
    assert failing.search_calls == 1
    assert backup.search_calls == 1


@pytest.mark.asyncio
async def test_unavailable_provider_skipped():
    off = _StubProvider("brave", available=False, results=[_result("https://b/1")])
    on = _StubProvider("searxng", results=[_result("https://s/1")])
    registry = SearchProviderRegistry()
    registry.register(off)
    registry.register(on)

    results = await registry.search("q")

    assert results[0].url == "https://s/1"
    assert off.search_calls == 0


@pytest.mark.asyncio
async def test_all_fail_returns_empty():
    a = _StubProvider("brave", raises=True)
    b = _StubProvider("searxng", raises=True)
    registry = SearchProviderRegistry()
    registry.register(a)
    registry.register(b)

    assert await registry.search("q") == []


def test_register_dedupes_fallback_chain():
    registry = SearchProviderRegistry()
    registry.register(_StubProvider("brave"))
    registry.register(_StubProvider("brave"))
    assert registry.list_providers() == ["brave"]


def test_populate_default_providers_registers_content_reach_without_creds(monkeypatch):
    """content_reach must appear in the fallback chain even when no API keys are set."""
    import sys
    import types
    from unittest.mock import MagicMock, patch

    from agent_loop.search.registry import SearchProviderRegistry, _populate_default_providers

    # Stub ssot_config so no Brave / SearXNG keys are set.
    fake_config = MagicMock()
    fake_config.searxng_instance_url = ""
    fake_config.brave_search_api_key = ""

    # Ensure autobot_shared.ssot_config exposes our fake config.
    ssot_mod = sys.modules.get("autobot_shared.ssot_config")
    if ssot_mod is None:
        ssot_mod = types.ModuleType("autobot_shared.ssot_config")
        sys.modules["autobot_shared.ssot_config"] = ssot_mod
    original_config = getattr(ssot_mod, "config", None)
    ssot_mod.config = fake_config  # type: ignore[attr-defined]

    # Stub content_reach imports so the test stays fully offline.
    stub_cr_registry = MagicMock()
    stub_cr_registry.get_chain = MagicMock(return_value=MagicMock())

    try:
        with patch("content_reach.registry.get_content_source_registry", return_value=stub_cr_registry):
            registry = SearchProviderRegistry()
            _populate_default_providers(registry)
    finally:
        if original_config is not None:
            ssot_mod.config = original_config  # type: ignore[attr-defined]
        else:
            del ssot_mod.config  # type: ignore[attr-defined]

    assert "content_reach" in registry.list_providers()
    # No SearXNG or Brave keys → only content_reach registered.
    assert registry.list_providers() == ["content_reach"]


def test_degraded_warning_when_only_content_reach(caplog):
    """One warning fires when only the keyless fallback is registered (#11665)."""
    import logging

    from agent_loop.search.registry import _warn_if_topic_search_degraded

    registry = SearchProviderRegistry()
    registry.register(_StubProvider("content_reach"))

    with caplog.at_level(logging.WARNING, logger="agent_loop.search.registry"):
        _warn_if_topic_search_degraded(registry)

    degraded = [r for r in caplog.records if "degraded" in r.getMessage()]
    assert len(degraded) == 1
    assert "SEARXNG_INSTANCE_URL" in degraded[0].getMessage()
    assert "BRAVE_SEARCH_API_KEY" in degraded[0].getMessage()


def test_no_degraded_warning_with_configured_provider(caplog):
    """A configured (credentialed) provider suppresses the degraded warning (#11665)."""
    import logging

    from agent_loop.search.registry import _warn_if_topic_search_degraded

    registry = SearchProviderRegistry()
    registry.register(_StubProvider("brave"))
    registry.register(_StubProvider("content_reach"))

    with caplog.at_level(logging.WARNING, logger="agent_loop.search.registry"):
        _warn_if_topic_search_degraded(registry)

    assert not [r for r in caplog.records if "degraded" in r.getMessage()]
