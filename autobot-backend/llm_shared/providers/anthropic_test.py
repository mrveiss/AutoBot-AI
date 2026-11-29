# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AnthropicProvider re-resolves its key from the vault on every call (#22628)."""

from __future__ import annotations

from llm_shared.providers.anthropic import AnthropicProvider


def test_a_vault_rotation_is_used_by_the_next_call(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "ANTHROPIC_API_KEY", "old-key")
    provider = AnthropicProvider(settings={"api_key": "explicit-key"})
    monkeypatch.setattr(provider, "_new_client", lambda **credential: dict(credential))
    first = provider._ensure_client()
    assert provider._ensure_client() is first
    assert first == {"api_key": "old-key"}  # pragma: allowlist secret
    monkeypatch.setitem(vault_mod._hydrated_keys, "ANTHROPIC_API_KEY", "rotated-key")
    assert provider._resolve_api_key() == "rotated-key"
    assert provider._ensure_client() == {"api_key": "rotated-key"}  # pragma: allowlist secret
