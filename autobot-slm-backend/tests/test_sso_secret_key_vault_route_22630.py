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
    assert session.commits == 0  # the caller commits, together with the SystemSecret row


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    [
        "HF_TOKEN",
        "sso:provider:not-a-uuid:client_secret",
        f"sso:provider:{PID}:issuer",
        f"sso:provider:{str(PID).upper()}:client_secret",
    ],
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


def _vault(monkeypatch, *, configured=True, create=None, rotate=None, listing=None):
    from user_management.services import vault_client

    monkeypatch.setattr(vault_client, "is_configured", lambda: configured)
    if create:
        monkeypatch.setattr(vault_client, "vault_create", create)
    if rotate:
        monkeypatch.setattr(vault_client, "vault_rotate", rotate)
    if listing:
        monkeypatch.setattr(vault_client, "vault_list", listing)


@pytest.mark.asyncio
async def test_no_vault_id_creates_the_vault_secret_and_records_its_id(monkeypatch):
    made = []

    async def fake_create(name, kind, value):
        made.append((name, value))
        return {"id": str(VID)}

    async def empty_list():
        return []

    _vault(monkeypatch, create=fake_create, listing=empty_list)
    provider = SimpleNamespace(config={"issuer": "x"})
    handled = await sso_secrets.SSOSecretsManager(_Session(provider)).store_from_secret_key(
        f"sso:provider:{PID}:client_secret", "v1"
    )
    assert handled is True
    assert made == [(f"sso:provider:{PID}:client_secret", "v1")]
    assert provider.config["client_secret_vault_id"] == str(VID)
    assert "client_secret" not in provider.config


@pytest.mark.asyncio
async def test_unconfigured_vault_takes_the_legacy_path_without_a_vault_scan(monkeypatch):
    legacy = []

    async def fake_legacy(_session, provider_id, config):
        legacy.append(provider_id)
        return {k: v for k, v in config.items() if k != "client_secret"} | {"client_secret_ref": "r"}

    async def boom():
        raise AssertionError("vault must not be listed when it is not configured")

    _vault(monkeypatch, configured=False, listing=boom)
    monkeypatch.setattr(sso_secrets, "_legacy_store", fake_legacy)
    provider = SimpleNamespace(config={})
    handled = await sso_secrets.SSOSecretsManager(_Session(provider)).store_from_secret_key(
        f"sso:provider:{PID}:client_secret", "v"
    )
    assert handled is True and legacy == [PID]
    assert provider.config == {"client_secret_ref": "r"}


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["rotate", "create"])
async def test_a_failing_vault_write_propagates_and_leaves_config_unchanged(monkeypatch, op):
    from user_management.services.vault_client import VaultClientError

    async def fail(*_a):
        raise VaultClientError("down")

    async def empty_list():
        return []

    _vault(monkeypatch, create=fail, rotate=fail, listing=empty_list)
    config = {"client_secret_vault_id": str(VID)} if op == "rotate" else {}
    provider = SimpleNamespace(config=dict(config))
    with pytest.raises(VaultClientError):
        await sso_secrets.SSOSecretsManager(_Session(provider)).store_from_secret_key(
            f"sso:provider:{PID}:client_secret", "v"
        )
    assert provider.config == config
