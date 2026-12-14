# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The OpenAI provider built by bootstrap and by the adapter follows a vault rotation (#22628).

Built the way production builds it (not ``OpenAIProvider(settings={})``): an explicit ``api_key``
injected at registration would freeze the provider at that key.
"""

from __future__ import annotations

from llm_shared import provider_registry
from llm_shared.adapters.openai_adapter import OpenAIAdapter
from llm_shared.provider_registry import ProviderRegistry


def _assert_follows_rotation(provider, monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    built: list[str | None] = []
    monkeypatch.setattr(provider, "_create_client", lambda: built.append(provider._resolve_api_key()) or object())
    provider._ensure_client()
    monkeypatch.setitem(vault_mod._hydrated_keys, "OPENAI_API_KEY", "rotated-key")
    provider._ensure_client()
    assert built == ["old-key", "rotated-key"]


def test_the_registered_provider_follows_a_rotation(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "OPENAI_API_KEY", "old-key")
    registry = ProviderRegistry()
    provider_registry._populate_default_providers(registry)
    provider = registry.get_provider_by_name("openai")
    assert provider is not None
    _assert_follows_rotation(provider, monkeypatch)


def test_the_adapter_provider_follows_a_rotation(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "OPENAI_API_KEY", "old-key")
    provider = OpenAIAdapter()._ensure_provider()
    _assert_follows_rotation(provider, monkeypatch)


def test_a_keyless_registered_provider_still_reports_auth_configured(monkeypatch) -> None:
    """The settings hold no key, yet the runtime fact records that a credential was resolved."""
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "OPENAI_API_KEY", "old-key")
    registry = ProviderRegistry()
    provider_registry._populate_default_providers(registry)
    provider = registry.get_provider_by_name("openai")
    assert provider is not None
    assert "api_key" not in provider.settings
    assert registry.get_provider_facts()["openai"].auth_configured is True
