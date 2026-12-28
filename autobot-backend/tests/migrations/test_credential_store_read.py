# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Postgres core test for the ConnectorCredentialStore unified read (#10088 / Task 3c-2).

Seeds an imported-style envelope secret (carrying the ``imported_from_sqlite`` marker)
and verifies the unified-read core resolves it by legacy id, decrypts via the owner's
user vault, and falls back (returns None) when not imported or not accessible.
"""

import base64
import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from autobot_shared.secrets_vault import VaultKind, VaultRef
from services.credential_read import read_imported_credential_in_session
from services.envelope_secrets_service import EnvelopeSecretsService
from tests.migrations.conftest import requires_postgres, run_alembic

pytestmark = [pytest.mark.migration_gate, requires_postgres]

_ROOT = base64.urlsafe_b64decode(base64.urlsafe_b64encode(bytes(range(32))))
_OWNER = uuid.uuid4()


@pytest.fixture()
async def session(fresh_db_url):
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed(session, legacy_id: str, value: bytes, owner=_OWNER):
    svc = EnvelopeSecretsService(root_key=_ROOT)
    secret = await svc.create(
        session,
        owner_vault=VaultRef(VaultKind.USER, str(owner)),
        name="connector:x:auth",
        secret_type="connector_oauth_token",
        plaintext=value,
        created_by=owner,
    )
    secret.extra_data = {"imported_from_sqlite": legacy_id}
    await session.flush()
    return secret


async def test_reads_imported_by_marker(session):
    await _seed(session, "legacy-1", b'{"token":"abc"}')
    await session.commit()
    out = await read_imported_credential_in_session(session, "legacy-1", str(_OWNER), _ROOT)
    assert out == {"created_by": str(_OWNER), "value": '{"token":"abc"}'}


async def test_returns_none_when_not_imported(session):
    await _seed(session, "legacy-1", b'{"token":"abc"}')
    await session.commit()
    assert await read_imported_credential_in_session(session, "no-such-id", str(_OWNER), _ROOT) is None


async def test_returns_none_on_owner_mismatch(session):
    await _seed(session, "legacy-1", b'{"token":"abc"}')
    await session.commit()
    # A different owner has no grant (and no marker+owner match) → fall back to SQLite.
    assert await read_imported_credential_in_session(session, "legacy-1", str(uuid.uuid4()), _ROOT) is None


async def test_returns_none_on_corrupt_row(session):
    # A marker-matched row with a malformed sealed_value (e.g. an unsupported format version)
    # must fall back, not escape an exception that would break a live connector load.
    secret = await _seed(session, "legacy-1", b'{"token":"abc"}')
    secret.sealed_value = {"v": 999, "garbage": True}
    await session.flush()
    await session.commit()
    assert await read_imported_credential_in_session(session, "legacy-1", str(_OWNER), _ROOT) is None


# ---------------------------------------------------------------------------
# #22629 / #10337 -- the real session helper + liveness guard, no mock of ``read_imported_credential_*``
# ---------------------------------------------------------------------------


class _SessionContext:
    """What ``get_async_session_factory()()`` returns: an async context yielding the test's real session."""

    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *exc):
        return False


def _legacy_row(tmp_path, updated_at: str) -> str:
    import sqlite3

    path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE secrets (id TEXT PRIMARY KEY, is_active INTEGER, expires_at TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO secrets VALUES ('legacy-1', 1, NULL, ?)", (updated_at,))
    conn.commit()
    conn.close()
    return path


async def _load_vault_first(monkeypatch, session, legacy_db: str):
    from types import SimpleNamespace

    from services.credential_read import load_imported_credential

    monkeypatch.setattr("autobot_shared.secrets_envelope.load_root_key", lambda: _ROOT)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _SessionContext(session))
    monkeypatch.setattr("services.secrets_service.get_secrets_service", lambda: SimpleNamespace(db_path=legacy_db))
    return await load_imported_credential("legacy-1", str(_OWNER))


async def test_vault_first_serves_the_vault_copy_when_legacy_is_not_newer(session, monkeypatch, tmp_path):
    await _seed(session, "legacy-1", b'{"token":"vault"}')
    await session.commit()
    out = await _load_vault_first(monkeypatch, session, _legacy_row(tmp_path, "2020-01-01T00:00:00+00:00"))
    assert out == {"created_by": str(_OWNER), "value": '{"token":"vault"}'}


async def test_a_newer_legacy_row_suppresses_the_stale_vault_copy(session, monkeypatch, tmp_path):
    await _seed(session, "legacy-1", b'{"token":"stale"}')
    await session.commit()
    out = await _load_vault_first(monkeypatch, session, _legacy_row(tmp_path, "2999-01-01T00:00:00+00:00"))
    assert out is None  # the caller falls back to the (authoritative) legacy row
