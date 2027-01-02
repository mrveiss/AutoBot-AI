# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A main-backend copy of a sign-on secret that is gone is always in the audit trail (#22656).

Its removal cannot be rolled back, so it is recorded also when a later step of the same delete fails.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_slm_vault_double as _slm_double  # tests/ is on sys.path via tests/conftest.py

from testkit.fake_async_session import FakeAsyncSession

_PROVIDER = uuid.UUID("7f1c2a9e-5b0d-4c3a-9e11-0a1b2c3d4e5f")


@pytest.fixture
def delete(monkeypatch):
    """The real manager and vault; only the main backend's client and the two lookups are stand-ins."""
    vault = _slm_double.install(monkeypatch)
    module = _slm_double.load_sso_secrets()
    removed = AsyncMock(return_value=True)
    monkeypatch.setattr(module, "slm_vault", vault.module)
    monkeypatch.setattr(
        module, "vault_client", SimpleNamespace(is_configured=lambda: True, delete_backend_copy=removed)
    )
    manager = module.SSOSecretsManager(FakeAsyncSession())
    manager._resolve_vault_id = AsyncMock(return_value=uuid.uuid4())
    manager._delete_legacy = AsyncMock(return_value=set())
    names = [f"sso:provider:{_PROVIDER}:{field}" for field in module.SENSITIVE_FIELDS]
    trail = lambda: [(e["resource"], e["actor"], e["operation"], e.get("store")) for e in vault.audit]  # noqa: E731
    return SimpleNamespace(manager=manager, vault=vault, removed=removed, names=names, trail=trail)


def _run(delete):
    return asyncio.run(delete.manager.delete_secrets(_PROVIDER, actor="admin-1"))


def test_a_copy_that_only_the_main_backend_held_is_recorded_with_its_store(delete):
    _run(delete)
    assert sorted(delete.trail()) == sorted((name, "admin-1", "delete", "main-backend") for name in delete.names)


def test_copies_that_are_gone_are_recorded_when_the_vault_step_fails(delete, monkeypatch):
    monkeypatch.setattr(
        delete.vault.module, "delete_secret", AsyncMock(side_effect=delete.vault.module.SlmVaultError("x"))
    )
    with pytest.raises(delete.vault.module.SlmVaultError):
        _run(delete)
    assert sorted(delete.trail()) == sorted((name, "admin-1", "delete", "main-backend") for name in delete.names)


def test_a_copy_that_is_gone_is_recorded_when_the_next_one_cannot_be_removed(delete):
    delete.removed.side_effect = [True, ConnectionError("down")]
    with pytest.raises(ConnectionError):
        _run(delete)
    assert delete.trail() == [(delete.names[0], "admin-1", "delete", "main-backend")]


def test_nothing_is_recorded_when_no_copy_was_removed(delete):
    delete.removed.side_effect = ConnectionError("down")
    with pytest.raises(ConnectionError):
        _run(delete)
    assert delete.trail() == []
