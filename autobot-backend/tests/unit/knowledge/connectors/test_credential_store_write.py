# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Routing tests for the ConnectorCredentialStore dual-write flag (#10088 / Task 3c-2).

Verifies the expand-phase write flag: off → no vault mirror (byte-identical to before);
on → each write also mirrors/deletes in the vault store. The mirror core itself is
exercised against Postgres in tests/migrations/test_credential_mirror.py.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from knowledge.connectors import credential_store as cs
from knowledge.connectors.credential_store import ConnectorCredentialStore


class _Auth:
    __sensitive_fields__ = frozenset({"token"})


class _FakeSvc:
    def create_secret(self, **kw):
        return {"id": "sid-1"}

    def get_secret(self, **kw):
        return {"created_by": "u1", "value": json.dumps({"token": "x"})}

    def update_secret(self, **kw):
        return True

    def delete_secret(self, **kw):
        return None


def test_write_flag_parsing(monkeypatch):
    monkeypatch.delenv(cs.VAULT_WRITE_ENV, raising=False)
    assert cs._vault_write_enabled() is True  # #22629: the vault is canonical, so every write mirrors by default
    for v in ("true", "1", "YES", " True "):
        monkeypatch.setenv(cs.VAULT_WRITE_ENV, v)
        assert cs._vault_write_enabled() is True
    for v in ("false", "0", "no", "off"):  # the operator rollback
        monkeypatch.setenv(cs.VAULT_WRITE_ENV, v)
        assert cs._vault_write_enabled() is False
    for v in ("", "nope"):  # blank or a typo keeps the default rather than silently stopping the mirror
        monkeypatch.setenv(cs.VAULT_WRITE_ENV, v)
        assert cs._vault_write_enabled() is True


async def test_store_flag_off_no_mirror(monkeypatch):
    monkeypatch.setattr(cs, "_vault_write_enabled", lambda: False)
    calls = []

    async def _m(*a, **k):
        calls.append(a)

    monkeypatch.setattr(cs, "mirror_credential_to_vault", _m)
    sid, sanitized = await ConnectorCredentialStore(_FakeSvc()).store("c1", "u1", _Auth, {"token": "t", "host": "h"})
    assert sid == "sid-1" and sanitized == {"host": "h"} and calls == []


async def test_store_flag_on_mirrors_with_name(monkeypatch):
    monkeypatch.setattr(cs, "_vault_write_enabled", lambda: True)
    calls = []

    async def _m(sqlite_id, owner_id, value, *, name=None, secret_type=None):
        calls.append((sqlite_id, owner_id, name, json.loads(value)))

    monkeypatch.setattr(cs, "mirror_credential_to_vault", _m)
    await ConnectorCredentialStore(_FakeSvc()).store("c1", "u1", _Auth, {"token": "t", "host": "h"})
    assert calls == [("sid-1", "u1", "connector:c1:auth", {"token": "t"})]  # only the sensitive field


async def test_rotate_flag_on_mirrors_update(monkeypatch):
    monkeypatch.setattr(cs, "_vault_write_enabled", lambda: True)
    calls = []

    async def _m(sqlite_id, owner_id, value, *, name=None, secret_type=None):
        calls.append((sqlite_id, owner_id, name, json.loads(value)))

    monkeypatch.setattr(cs, "mirror_credential_to_vault", _m)
    await ConnectorCredentialStore(_FakeSvc()).rotate("sid-9", {"token": "new"}, "u1")
    assert calls == [("sid-9", "u1", None, {"token": "new"})]  # update path → no name


async def test_revoke_flag_on_deletes(monkeypatch):
    monkeypatch.setattr(cs, "_vault_write_enabled", lambda: True)
    calls = []

    async def _d(sqlite_id, owner_id):
        calls.append((sqlite_id, owner_id))

    monkeypatch.setattr(cs, "delete_credential_from_vault", _d)
    await ConnectorCredentialStore(_FakeSvc()).revoke("sid-9", "u1")
    assert calls == [("sid-9", "u1")]


# ---------------------------------------------------------------------------
# #10337 -- a failed vault mirror (and a failed vault delete) never breaks the committed legacy write
# ---------------------------------------------------------------------------


@pytest.fixture
def vault_down(monkeypatch):
    """The real ``mirror_credential_to_vault`` with the vault write AND the vault delete both failing."""
    from services import credential_write as cw

    delete = AsyncMock(side_effect=ConnectionError("vault delete down"))
    monkeypatch.setattr(cs, "_vault_write_enabled", lambda: True)
    monkeypatch.setattr(cw, "_root_key_or_none", lambda: b"k" * 32)
    monkeypatch.setattr(cw, "mirror_in_session", AsyncMock(side_effect=RuntimeError("vault write down")))
    monkeypatch.setattr(cw, "_delete_vault_copy", delete)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: MagicMock())
    return delete


class _RecordingSvc(_FakeSvc):
    def __init__(self):
        self.updates = []

    def get_secret(self, **kw):
        return {"created_by": "u1", "value": json.dumps({"token": "x"}), "metadata": {}}

    def update_secret(self, **kw):
        self.updates.append(kw["value"])
        return True


async def test_store_survives_a_failed_mirror_and_a_failed_delete(vault_down):
    sid, sanitized = await ConnectorCredentialStore(_FakeSvc()).store("c1", "u1", _Auth, {"token": "t", "host": "h"})
    assert sid == "sid-1" and sanitized == {"host": "h"}
    vault_down.assert_not_awaited()


async def test_rotate_survives_a_failed_mirror_and_a_failed_delete(vault_down):
    svc = _RecordingSvc()
    await ConnectorCredentialStore(svc).rotate("sid-1", {"token": "new"}, "u1")
    assert json.loads(svc.updates[0])["token"] == "new"
    vault_down.assert_not_awaited()


async def test_oauth_refresh_survives_a_failed_mirror_and_a_failed_delete(vault_down, monkeypatch):
    from knowledge.connectors import oauth_flow

    async def _refreshed(*a, **k):
        return {"access_token": "fresh", "expires_in": 3600}

    async def _connector(*a, **k):
        return None

    svc = _RecordingSvc()
    monkeypatch.setattr(oauth_flow, "refresh_access_token", _refreshed)
    monkeypatch.setattr(oauth_flow, "find_provider", lambda name: None)
    monkeypatch.setattr(cs, "pinned_token_connector", _connector)
    store = ConnectorCredentialStore(svc)
    monkeypatch.setattr(store, "_resolve_app_credentials", lambda creds: ("https://t.example/token", "cid", "sec"))
    token = await store._refresh_and_store("sid-1", "u1", {"refresh_token": "r", "provider": "p"})
    assert token == "fresh" and json.loads(svc.updates[0])["access_token"] == "fresh"
    vault_down.assert_not_awaited()
