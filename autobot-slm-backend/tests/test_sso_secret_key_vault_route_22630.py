# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A Secrets-page edit of an ``sso:provider:`` key reaches the vault copy (#22630).

SSO reads the vault first and the vault mirror excludes these keys, so the
SystemSecret row alone left the edit shadowed by the stale vault value.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT), str(ROOT.parent)):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from user_management.services import sso_secrets  # noqa: E402

PID = uuid.uuid4()
VID = uuid.uuid4()


class _Session:
    def __init__(self, provider):
        self.provider = provider
        self.commits = 0

    async def execute(self, _stmt):
        return SimpleNamespace(scalar_one_or_none=lambda: self.provider)

    async def commit(self):
        self.commits += 1


@pytest.mark.asyncio
async def test_edit_rotates_existing_vault_secret_and_keeps_config_sanitized(monkeypatch):
    from user_management.services import vault_client

    rotated = []

    async def fake_rotate(vault_id, value):
        rotated.append((vault_id, value))

    monkeypatch.setattr(vault_client, "is_configured", lambda: True)
    monkeypatch.setattr(vault_client, "vault_rotate", fake_rotate)
    provider = SimpleNamespace(config={"client_secret_vault_id": str(VID), "issuer": "x"})
    session = _Session(provider)

    handled = await sso_secrets.SSOSecretsManager(session).store_from_secret_key(
        f"sso:provider:{PID}:client_secret", "new-value"
    )

    assert handled is True
    assert rotated == [(VID, "new-value")]
    assert "client_secret" not in provider.config
    assert provider.config["client_secret_vault_id"] == str(VID)
    assert session.commits == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    ["HF_TOKEN", "sso:provider:not-a-uuid:client_secret", f"sso:provider:{PID}:issuer"],
)
async def test_non_sso_or_malformed_keys_are_left_alone(key):
    session = _Session(None)
    assert await sso_secrets.SSOSecretsManager(session).store_from_secret_key(key, "v") is False
    assert session.commits == 0


@pytest.mark.asyncio
async def test_key_without_a_provider_is_legacy_only(monkeypatch):
    session = _Session(None)
    handled = await sso_secrets.SSOSecretsManager(session).store_from_secret_key(
        f"sso:provider:{PID}:bind_password", "v"
    )
    assert handled is False
    assert session.commits == 0
