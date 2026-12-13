# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A Secrets-page edit of an ``sso:provider:`` key reaches the vault copy (#22630).

SSO reads the vault first and the vault mirror excludes these keys, so the
SystemSecret row alone left the edit shadowed by the stale vault value.
"""

from __future__ import annotations

import importlib.util
import sys
import uuid
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT), str(ROOT.parent)):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from testkit.fake_async_session import FakeAsyncSession  # noqa: E402

# Fixed, not uuid4(): PID is part of parametrize ids, and every xdist worker must collect identical ids.
PID = uuid.UUID("00000000-0000-4000-8000-0000000022a0")
VID = uuid.UUID("00000000-0000-4000-8000-0000000022a1")


class VaultClientError(Exception):
    """Stand-in for the vault client's error type, carried by the stand-in module."""


@pytest.fixture()
def env(monkeypatch):
    """The REAL sso_secrets loaded by path, with per-test vault/model stand-ins.

    Other SLM tests leave ``user_management*`` MagicMocks in ``sys.modules``, so nothing here
    resolves through them: the lazy imports inside the manager find the stand-ins installed below,
    and pytest restores ``sys.modules`` afterwards.
    """
    spec = importlib.util.spec_from_file_location(
        "_sso_secrets_under_test_22630", ROOT / "user_management/services/sso_secrets.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "select", lambda *_a: SimpleNamespace(where=lambda *_b: None))

    def package(name):
        pkg = ModuleType(name)
        pkg.__path__ = []
        return pkg

    vault = ModuleType("user_management.services.vault_client")
    vault.VaultClientError = VaultClientError
    vault.is_configured = lambda: True

    async def unexpected(*_a):
        raise AssertionError("this test did not expect that vault call")

    vault.vault_create = vault.vault_rotate = vault.vault_list = unexpected
    models_sso = ModuleType("user_management.models.sso")
    models_sso.SSOProvider = type("SSOProvider", (), {"id": None})
    for name, mod in {
        "user_management": package("user_management"),
        "user_management.services": package("user_management.services"),
        "user_management.models": package("user_management.models"),
        "user_management.models.sso": models_sso,
        "user_management.services.vault_client": vault,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return SimpleNamespace(manager=module.SSOSecretsManager, vault=vault, module=module)


@pytest.mark.asyncio
async def test_edit_rotates_existing_vault_secret_and_keeps_config_sanitized(env):
    rotated = []

    async def fake_rotate(vault_id, value):
        rotated.append((vault_id, value))

    env.vault.is_configured = lambda: True
    env.vault.vault_rotate = fake_rotate
    provider = SimpleNamespace(config={"client_secret_vault_id": str(VID), "issuer": "x"})
    session = FakeAsyncSession(default_result=[provider])

    handled = await env.manager(session).store_from_secret_key(f"sso:provider:{PID}:client_secret", "new-value")

    assert handled is True
    assert rotated == [(VID, "new-value")]
    assert "client_secret" not in provider.config
    assert provider.config["client_secret_vault_id"] == str(VID)
    assert session.commits == 0  # the route commits the user-management session after the vault write
    assert len(session.statements) == 1  # the provider is looked up on the session it was given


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
async def test_non_sso_or_malformed_keys_are_left_alone(env, key):
    session = FakeAsyncSession()
    assert await env.manager(session).store_from_secret_key(key, "v") is False
    assert session.commits == 0


@pytest.mark.asyncio
async def test_key_without_a_provider_is_legacy_only(env):
    session = FakeAsyncSession()
    handled = await env.manager(session).store_from_secret_key(f"sso:provider:{PID}:bind_password", "v")
    assert handled is False
    assert session.commits == 0


def _vault(env, *, configured=True, create=None, rotate=None, listing=None):
    env.vault.is_configured = lambda: configured
    if create:
        env.vault.vault_create = create
    if rotate:
        env.vault.vault_rotate = rotate
    if listing:
        env.vault.vault_list = listing


@pytest.mark.asyncio
async def test_no_vault_id_creates_the_vault_secret_and_records_its_id(env):
    made = []

    async def fake_create(name, kind, value):
        made.append((name, value))
        return {"id": str(VID)}

    async def empty_list():
        return []

    _vault(env, create=fake_create, listing=empty_list)
    provider = SimpleNamespace(config={"issuer": "x"})
    handled = await env.manager(FakeAsyncSession(default_result=[provider])).store_from_secret_key(
        f"sso:provider:{PID}:client_secret", "v1"
    )
    assert handled is True
    assert made == [(f"sso:provider:{PID}:client_secret", "v1")]
    assert provider.config["client_secret_vault_id"] == str(VID)
    assert "client_secret" not in provider.config


@pytest.mark.asyncio
async def test_unconfigured_vault_leaves_the_row_as_the_store_and_touches_no_session(env):
    async def boom(*_a):
        raise AssertionError("the vault must not be listed or written when it is not configured")

    _vault(env, configured=False, create=boom, rotate=boom, listing=boom)
    provider = SimpleNamespace(config={})
    session = FakeAsyncSession(default_result=[provider])
    handled = await env.manager(session).store_from_secret_key(f"sso:provider:{PID}:client_secret", "v")
    assert handled is False
    assert session.statements == [] and provider.config == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["rotate", "create"])
async def test_a_failing_vault_write_propagates_and_leaves_config_unchanged(env, op):
    async def fail(*_a):
        raise VaultClientError("down")

    async def empty_list():
        return []

    _vault(env, create=fail, rotate=fail, listing=empty_list)
    config = {"client_secret_vault_id": str(VID)} if op == "rotate" else {}
    provider = SimpleNamespace(config=dict(config))
    with pytest.raises(VaultClientError):
        await env.manager(FakeAsyncSession(default_result=[provider])).store_from_secret_key(
            f"sso:provider:{PID}:client_secret", "v"
        )
    assert provider.config == config
