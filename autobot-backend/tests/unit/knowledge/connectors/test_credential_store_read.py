# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Routing tests for the ConnectorCredentialStore vault-read flag (#10088 / Task 3c-2, Task 5).

Verifies the expand-phase feature flag: off → SQLite only (byte-identical to before);
on → vault envelope store first with SQLite fallback. The vault core itself is exercised
against Postgres in tests/migrations/test_credential_store_read.py. get_access_token
(OAuth-managed connector tokens) follows the same read-first routing as load() (Task 5).

#22629: the vault is the canonical store, so both flags default ON. The round-trip tests at the end enter a
credential through ``store()``, check it reached the vault by KEY NAME (never by value), rotate it, and check the
consumer (``load()``) resolves the rotated value.
"""

import json

import pytest

from knowledge.connectors import credential_store as cs
from knowledge.connectors.credential_store import ConnectorCredentialStore


class _FakeSvc:
    """Stand-in for the sync SQLite SecretsService."""

    def __init__(self, secret=None):
        self._secret = secret
        self.get_calls = 0

    def get_secret(self, **kw):
        self.get_calls += 1
        return self._secret


def test_flag_parsing(monkeypatch):
    monkeypatch.delenv(cs.VAULT_READ_ENV, raising=False)
    assert cs._vault_read_enabled() is True  # #22629: the vault is canonical, so the default is on
    for v in ("true", "1", "YES", " True "):
        monkeypatch.setenv(cs.VAULT_READ_ENV, v)
        assert cs._vault_read_enabled() is True
    for v in ("false", "0", "no", "off"):
        monkeypatch.setenv(cs.VAULT_READ_ENV, v)
        assert cs._vault_read_enabled() is False
    for v in ("", "nope"):  # blank or a typo keeps the default rather than silently switching the vault off
        monkeypatch.setenv(cs.VAULT_READ_ENV, v)
        assert cs._vault_read_enabled() is True


async def test_load_flag_off_uses_sqlite_only(monkeypatch):
    monkeypatch.setattr(cs, "_vault_read_enabled", lambda: False)

    async def _boom(*a, **k):
        raise AssertionError("vault path must not be consulted when flag is off")

    monkeypatch.setattr(cs, "load_imported_credential", _boom)
    svc = _FakeSvc({"created_by": "u1", "value": json.dumps({"token": "sqlite"})})
    out = await ConnectorCredentialStore(svc).load("sid", {"host": "h"}, object, "u1")
    assert out == {"host": "h", "token": "sqlite"} and svc.get_calls == 1


async def test_load_flag_on_prefers_vault(monkeypatch):
    monkeypatch.setattr(cs, "_vault_read_enabled", lambda: True)

    async def _vault(secret_id, owner_id):
        return {"created_by": owner_id, "value": json.dumps({"token": "vault"})}

    monkeypatch.setattr(cs, "load_imported_credential", _vault)
    svc = _FakeSvc({"created_by": "u1", "value": json.dumps({"token": "sqlite"})})
    out = await ConnectorCredentialStore(svc).load("sid", {"host": "h"}, object, "u1")
    assert out == {"host": "h", "token": "vault"} and svc.get_calls == 0  # SQLite untouched


async def test_load_flag_on_falls_back_when_not_imported(monkeypatch):
    monkeypatch.setattr(cs, "_vault_read_enabled", lambda: True)

    async def _none(secret_id, owner_id):
        return None

    monkeypatch.setattr(cs, "load_imported_credential", _none)
    svc = _FakeSvc({"created_by": "u1", "value": json.dumps({"token": "sqlite"})})
    out = await ConnectorCredentialStore(svc).load("sid", {"host": "h"}, object, "u1")
    assert out == {"host": "h", "token": "sqlite"} and svc.get_calls == 1


# ---------------------------------------------------------------------------
# get_access_token — OAuth "connector tokens" follow the same read-first cutover
# as load() (#10088 Task 5: repoint the bridge so OAuth tokens aren't left behind).
# ---------------------------------------------------------------------------


async def test_get_access_token_flag_off_uses_sqlite_only(monkeypatch):
    monkeypatch.setattr(cs, "_vault_read_enabled", lambda: False)

    async def _boom(*a, **k):
        raise AssertionError("vault path must not be consulted when flag is off")

    monkeypatch.setattr(cs, "load_imported_credential", _boom)
    svc = _FakeSvc({"created_by": "u1", "value": json.dumps({"access_token": "sqlite-token"})})
    token = await ConnectorCredentialStore(svc).get_access_token("sid", "u1")
    assert token == "sqlite-token" and svc.get_calls == 1


async def test_get_access_token_flag_on_prefers_vault(monkeypatch):
    monkeypatch.setattr(cs, "_vault_read_enabled", lambda: True)

    async def _vault(secret_id, owner_id):
        return {"created_by": owner_id, "value": json.dumps({"access_token": "vault-token"})}

    monkeypatch.setattr(cs, "load_imported_credential", _vault)
    svc = _FakeSvc({"created_by": "u1", "value": json.dumps({"access_token": "sqlite-token"})})
    token = await ConnectorCredentialStore(svc).get_access_token("sid", "u1")
    assert token == "vault-token" and svc.get_calls == 0  # SQLite untouched


async def test_get_access_token_flag_on_falls_back_when_not_imported(monkeypatch):
    monkeypatch.setattr(cs, "_vault_read_enabled", lambda: True)

    async def _none(secret_id, owner_id):
        return None

    monkeypatch.setattr(cs, "load_imported_credential", _none)
    svc = _FakeSvc({"created_by": "u1", "value": json.dumps({"access_token": "sqlite-token"})})
    token = await ConnectorCredentialStore(svc).get_access_token("sid", "u1")
    assert token == "sqlite-token" and svc.get_calls == 1


async def test_get_access_token_vault_path_never_logs_secret_value(monkeypatch, caplog):
    monkeypatch.setattr(cs, "_vault_read_enabled", lambda: True)
    plaintext = "super-secret-access-value-xyz"

    async def _vault(secret_id, owner_id):
        return {"created_by": owner_id, "value": json.dumps({"access_token": plaintext})}

    monkeypatch.setattr(cs, "load_imported_credential", _vault)
    svc = _FakeSvc({"created_by": "u1", "value": json.dumps({"access_token": "unused"})})

    with caplog.at_level("DEBUG"):
        token = await ConnectorCredentialStore(svc).get_access_token("sid", "u1")

    assert token == plaintext
    assert plaintext not in caplog.text


# ---------------------------------------------------------------------------
# #22629 — the vault is canonical: enter -> in the vault by name -> rotate -> consumer sees the rotation
# ---------------------------------------------------------------------------


class _Auth:
    __sensitive_fields__ = frozenset({"key"})


class _WritableSvc:
    """A sync-store stand-in that records writes like SecretsService does."""

    def __init__(self):
        self.rows: dict[str, dict] = {}

    def create_secret(self, *, name, secret_type, value, scope, metadata, created_by, secret_id=None):
        sid = secret_id or "sid-1"
        self.rows[sid] = {"id": sid, "created_by": created_by, "value": value, "metadata": metadata}
        return {"id": sid}

    def get_secret(self, *, secret_id, include_value=False, accessed_by=None):
        return self.rows.get(secret_id)

    def update_secret(self, *, secret_id, value, updated_by):
        self.rows[secret_id]["value"] = value
        return True


class _FakeVault:
    """The envelope store: copies keyed by legacy id, with the NAME each was created under."""

    def __init__(self):
        self.copies: dict[str, str] = {}
        self.names: dict[str, str] = {}

    async def mirror(self, sqlite_id, owner_id, value, *, name=None, secret_type=None):
        if name:
            self.names[sqlite_id] = name
        self.copies[sqlite_id] = value

    async def load(self, secret_id, owner_id):
        value = self.copies.get(secret_id)
        return None if value is None else {"created_by": owner_id, "value": value}


@pytest.fixture
def vault(monkeypatch):
    monkeypatch.delenv(cs.VAULT_READ_ENV, raising=False)  # the defaults, not an override
    monkeypatch.delenv(cs.VAULT_WRITE_ENV, raising=False)
    fake = _FakeVault()
    monkeypatch.setattr(cs, "mirror_credential_to_vault", fake.mirror)
    monkeypatch.setattr(cs, "load_imported_credential", fake.load)
    return fake


async def test_both_vault_flags_default_on(monkeypatch):
    monkeypatch.delenv(cs.VAULT_READ_ENV, raising=False)
    monkeypatch.delenv(cs.VAULT_WRITE_ENV, raising=False)
    assert cs._vault_read_enabled() is True and cs._vault_write_enabled() is True


async def test_a_stored_credential_is_in_the_vault_by_name_and_a_rotation_reaches_the_consumer(vault):
    svc = _WritableSvc()
    store = ConnectorCredentialStore(svc)

    secret_id, sanitized = await store.store("c1", "u1", _Auth, {"key": "first-value", "header": "X-H"})

    assert vault.names[secret_id] == "connector:c1:auth"  # checked by key name, never by value
    assert "key" not in sanitized
    assert (await store.load(secret_id, sanitized, _Auth, "u1"))["key"] == "first-value"

    await store.rotate(secret_id, {"key": "second-value"}, "u1")

    assert (await store.load(secret_id, sanitized, _Auth, "u1"))["key"] == "second-value"


async def test_a_legacy_only_credential_is_still_served_until_migrated(vault):
    svc = _WritableSvc()
    svc.rows["legacy-1"] = {"id": "legacy-1", "created_by": "u1", "value": json.dumps({"key": "legacy-value"})}

    out = await ConnectorCredentialStore(svc).load("legacy-1", {}, _Auth, "u1")

    assert out == {"key": "legacy-value"} and "legacy-1" not in vault.copies  # read-through copies nothing


# ---------------------------------------------------------------------------
# #10337 / #10088 — a vault copy is served only while the legacy row is live (revoke-resurrection guard)
# ---------------------------------------------------------------------------


def _legacy_db(tmp_path, *, active=1, expires_at=None, present=True, updated_at="2020-01-01T00:00:00+00:00"):
    import sqlite3
    import uuid

    path = str(tmp_path / f"legacy-{uuid.uuid4().hex}.db")  # a fresh database per call: a test may build two
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE secrets (id TEXT PRIMARY KEY, is_active INTEGER, expires_at TEXT, updated_at TEXT)")
    if present:
        conn.execute("INSERT INTO secrets VALUES ('sid', ?, ?, ?)", (active, expires_at, updated_at))
    conn.commit()
    conn.close()
    return path


async def _load_with_vault_copy(monkeypatch, db_path):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from services import credential_read as cr

    async def _in_session(session, secret_id, owner_id, root_key):
        return {"created_by": owner_id, "value": "vault-copy"}, datetime(2024, 1, 1, tzinfo=timezone.utc)

    class _Session:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("autobot_shared.secrets_envelope.load_root_key", lambda: b"k")
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: _Session)
    monkeypatch.setattr(cr, "read_imported_credential_with_stamp_in_session", _in_session)
    monkeypatch.setattr("services.secrets_service.get_secrets_service", lambda: SimpleNamespace(db_path=db_path))
    return await cr.load_imported_credential("sid", "u1")


async def test_active_legacy_row_serves_the_vault_copy(monkeypatch, tmp_path):
    assert await _load_with_vault_copy(monkeypatch, _legacy_db(tmp_path)) == {"created_by": "u1", "value": "vault-copy"}


async def test_revoked_legacy_row_never_serves_a_stale_vault_copy(monkeypatch, tmp_path):
    assert await _load_with_vault_copy(monkeypatch, _legacy_db(tmp_path, active=0)) is None


async def test_absent_legacy_row_never_serves_a_stale_vault_copy(monkeypatch, tmp_path):
    assert await _load_with_vault_copy(monkeypatch, _legacy_db(tmp_path, present=False)) is None


async def test_expired_legacy_row_never_serves_a_vault_copy(monkeypatch, tmp_path):
    db = _legacy_db(tmp_path, expires_at="2000-01-01T00:00:00+00:00")
    assert await _load_with_vault_copy(monkeypatch, db) is None


async def test_legacy_row_newer_than_the_vault_copy_never_serves_the_stale_copy(monkeypatch, tmp_path):
    """The mirror failed and the writer never deletes (#17038): SQLite holds a rotation the vault copy predates, and
    the read-side guard alone refuses the stale copy (#10337)."""
    db = _legacy_db(tmp_path, updated_at="2025-06-01T00:00:00Z")
    assert await _load_with_vault_copy(monkeypatch, db) is None


async def test_a_naive_vault_stamp_is_read_as_utc_not_a_type_error(monkeypatch, tmp_path):
    """An ORM ``updated_at`` without tzinfo must compare with the legacy stamp, never raise ``TypeError``."""
    from datetime import datetime

    from services import credential_read as cr

    db = _legacy_db(tmp_path, updated_at="2025-06-01T00:00:00+00:00")
    assert cr._legacy_row_is_live_sync(db, "sid", datetime(2024, 1, 1)) is False  # naive, older than legacy
    assert cr._legacy_row_is_live_sync(db, "sid", datetime(2026, 1, 1)) is True  # naive, newer than legacy


async def test_a_sqlite_error_in_the_liveness_check_never_serves_the_vault_copy(monkeypatch, tmp_path, caplog):
    import logging

    with caplog.at_level(logging.WARNING):
        out = await _load_with_vault_copy(monkeypatch, str(tmp_path / "no-such-dir" / "legacy.db"))
    assert out is None and "Legacy liveness check failed" in caplog.text and "vault-copy" not in caplog.text


async def test_an_expiry_in_z_form_is_compared_as_a_time_not_a_string(monkeypatch, tmp_path):
    assert await _load_with_vault_copy(monkeypatch, _legacy_db(tmp_path, expires_at="2000-01-01T00:00:00Z")) is None
    assert await _load_with_vault_copy(monkeypatch, _legacy_db(tmp_path, expires_at="2999-01-01T00:00:00Z")) == {
        "created_by": "u1",
        "value": "vault-copy",
    }
