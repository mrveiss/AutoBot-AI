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
    provider = AnthropicProvider(settings={})
    monkeypatch.setattr(provider, "_new_client", lambda **credential: dict(credential))
    first = provider._ensure_client()
    assert provider._ensure_client() is first
    assert first == {"api_key": "old-key"}  # pragma: allowlist secret
    monkeypatch.setitem(vault_mod._hydrated_keys, "ANTHROPIC_API_KEY", "rotated-key")
    assert provider._resolve_api_key() == "rotated-key"
    assert provider._ensure_client() == {"api_key": "rotated-key"}  # pragma: allowlist secret


def test_an_explicit_key_beats_the_vault_and_run_scope_never_gets_it(monkeypatch) -> None:
    """#22628: per-run/per-user key wins; run-scoped settings with no key fail closed."""
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "ANTHROPIC_API_KEY", "system-key")
    scoped = AnthropicProvider(settings={"api_key": "run-key", "scoped_credentials": True})  # pragma: allowlist secret
    assert scoped._resolve_api_key() == "run-key"  # pragma: allowlist secret
    assert AnthropicProvider(settings={"scoped_credentials": True})._resolve_api_key() is None
