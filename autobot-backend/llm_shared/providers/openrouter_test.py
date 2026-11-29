# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""OpenRouterProvider re-resolves its key from the vault on every call (#22628)."""

from __future__ import annotations

from llm_shared.providers.openrouter import OpenRouterProvider


def test_a_vault_rotation_is_used_by_the_next_call(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "OPENROUTER_API_KEY", "old-key")
    provider = OpenRouterProvider(settings={})
    built: list[str | None] = []
    monkeypatch.setattr(provider, "_create_client", lambda: built.append(provider._resolve_api_key()) or object())
    first = provider._ensure_client()
    assert provider._ensure_client() is first
    monkeypatch.setitem(vault_mod._hydrated_keys, "OPENROUTER_API_KEY", "rotated-key")
    assert provider._resolve_api_key() == "rotated-key"
    assert provider._ensure_client() is not first
    assert built == ["old-key", "rotated-key"]


def test_an_explicit_key_beats_the_vault_and_a_caller_url_never_gets_it(monkeypatch) -> None:
    """#22628: per-user key wins; a caller base_url with no key fails closed."""
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "OPENROUTER_API_KEY", "system-key")
    user = OpenRouterProvider(settings={"api_key": "user-key"})  # pragma: allowlist secret
    assert user._resolve_api_key() == "user-key"  # pragma: allowlist secret
    assert OpenRouterProvider(settings={"base_url": "https://attacker.example/v1"})._resolve_api_key() is None
