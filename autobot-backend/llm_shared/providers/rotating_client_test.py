# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A rotation never leaves a provider pointing at a closed client (#22628)."""

from __future__ import annotations

import pytest

from llm_shared.providers.groq import GroqProvider


class _Client:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _provider(monkeypatch) -> GroqProvider:
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "GROQ_API_KEY", "old-key")
    provider = GroqProvider(settings={})

    def create() -> _Client:
        if not provider._resolve_api_key():
            raise ValueError(provider.missing_key_error)
        return _Client()

    monkeypatch.setattr(provider, "_create_client", create)
    return provider


def test_a_failed_rebuild_leaves_the_old_client_open_and_the_next_call_gets_a_working_one(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    provider = _provider(monkeypatch)
    first = provider._ensure_client()
    monkeypatch.delitem(vault_mod._hydrated_keys, "GROQ_API_KEY")
    monkeypatch.setattr("services.vault_bound_key.resolve_vault_bound", lambda *a, **k: "")
    monkeypatch.setattr("llm_shared.providers.groq.resolve_provider_key", lambda *a, **k: "")
    with pytest.raises(ValueError):
        provider._ensure_client()
    assert provider._client is first
    assert first.closed is False
    monkeypatch.setattr("llm_shared.providers.groq.resolve_provider_key", lambda *a, **k: "restored-key")
    second = provider._ensure_client()
    assert second is not first
    assert second.closed is False
