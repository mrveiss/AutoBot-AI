# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``VaultBoundIntegrationConfig.token`` follows the vault (#22628)."""

from __future__ import annotations

import services.provider_key_vault as vault_mod
from integrations.vault_bound_config import VaultBoundIntegrationConfig


def test_the_token_follows_a_rotation_and_falls_back_to_the_built_value(monkeypatch) -> None:
    config = VaultBoundIntegrationConfig.for_token("DISCORD_BOT_TOKEN", "built-with", name="d", provider="discord")
    assert config.token == "built-with"
    monkeypatch.setitem(vault_mod._hydrated_keys, "DISCORD_BOT_TOKEN", "old")
    assert config.token == "old"
    monkeypatch.setitem(vault_mod._hydrated_keys, "DISCORD_BOT_TOKEN", "rotated")
    assert config.token == "rotated"
