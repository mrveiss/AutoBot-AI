# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``VaultBoundIntegrationConfig.token`` follows the vault (#22628)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import integrations.communication_integration as comm_mod
import services.provider_key_vault as vault_mod
from integrations.vault_bound_config import VaultBoundIntegrationConfig


def test_the_token_follows_a_rotation_and_falls_back_to_the_built_value(monkeypatch) -> None:
    config = VaultBoundIntegrationConfig.for_token("DISCORD_BOT_TOKEN", "built-with", name="d", provider="discord")
    assert config.token == "built-with"
    monkeypatch.setitem(vault_mod._hydrated_keys, "DISCORD_BOT_TOKEN", "old")
    assert config.token == "old"
    monkeypatch.setitem(vault_mod._hydrated_keys, "DISCORD_BOT_TOKEN", "rotated")
    assert config.token == "rotated"


@pytest.mark.asyncio
async def test_slack_charges_the_rate_limit_bucket_of_the_token_it_sends(monkeypatch) -> None:
    """One token is resolved per request: the Authorization header and the bucket agree after a rotation."""
    config = VaultBoundIntegrationConfig.for_token("SLACK_BOT_TOKEN", "built-with", name="s", provider="slack")
    slack = comm_mod.SlackIntegration(config)  # built before any patch that records calls
    acquire = AsyncMock(return_value=True)
    monkeypatch.setattr(comm_mod._shared_rate_limiter, "acquire", acquire)
    resp = AsyncMock(status=200, headers={})
    resp.json = AsyncMock(return_value={"ok": True})
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    sent = MagicMock(return_value=resp)
    monkeypatch.setattr(comm_mod, "_vendor_request", sent)

    for token in ("token-a", "token-b"):
        monkeypatch.setitem(vault_mod._hydrated_keys, "SLACK_BOT_TOKEN", token)
        await slack._make_slack_request("POST", "https://slack.invalid/api/x")

    assert [c.args[0] for c in acquire.call_args_list] == ["token-a", "token-b"]
    assert [c.kwargs["headers"]["Authorization"] for c in sent.call_args_list] == ["Bearer token-a", "Bearer token-b"]
