# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""ClaudeCodeBackend re-resolves its Anthropic key from the vault on every use (#22628)."""

from __future__ import annotations

from services.execution.claude_code_backend import ClaudeCodeBackend


def test_a_vault_rotation_is_used_by_the_next_call(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    monkeypatch.setitem(vault_mod._hydrated_keys, "ANTHROPIC_API_KEY", "old-key")
    backend = ClaudeCodeBackend()
    assert backend._resolve_api_key() == "old-key"
    monkeypatch.setitem(vault_mod._hydrated_keys, "ANTHROPIC_API_KEY", "rotated-key")
    assert backend._resolve_api_key() == "rotated-key"
