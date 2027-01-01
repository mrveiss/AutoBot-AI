# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which legacy rows an import reads, and the expiry they keep (#22647); ``tests/migrations`` covers the write."""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from datetime import timedelta

import pytest

from autobot_shared.time_utils import now_utc, parse_utc_iso
from services import sqlite_secrets_importer as importer
from services.credential_write import CONNECTOR_NAME_PREFIX
from services.sqlite_secrets_importer import _build_secret_grant, _read_active_rows

_PAST = (now_utc() - timedelta(minutes=5)).isoformat()
_FUTURE = (now_utc() + timedelta(days=1)).isoformat()

#: id -> (name, expires_at, is_active)
_ROWS = {
    "no-expiry": ("connector:a:auth", None, 1),
    "later": ("connector:b:auth", _FUTURE, 1),
    "expired": ("connector:c:auth", _PAST, 1),
    "inactive": ("connector:d:auth", None, 0),
    "other-kind": ("deploy-key", None, 1),
    "other-case": ("Connector:e:auth", None, 1),
    "inner": ("my-connector:f:auth", None, 1),
}


@pytest.fixture
def legacy_store(tmp_path) -> str:
    path = str(tmp_path / "secrets.db")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE secrets (id TEXT PRIMARY KEY, name TEXT, description TEXT, secret_type TEXT, "
        "encrypted_value TEXT, scope TEXT, chat_id TEXT, created_by TEXT, expires_at TEXT, is_active INTEGER)"
    )
    conn.executemany(
        "INSERT INTO secrets (id, name, expires_at, is_active) VALUES (?,?,?,?)",
        [(row_id, *columns) for row_id, columns in _ROWS.items()],
    )
    conn.commit()
    conn.close()
    return path


def _ids(path: str, **kwargs) -> set[str]:
    return {row["id"] for row in _read_active_rows(path, **kwargs)}


def test_only_active_unexpired_rows_with_the_prefix_are_read(legacy_store) -> None:
    assert _ids(legacy_store, name_prefix=CONNECTOR_NAME_PREFIX) == {"no-expiry", "later"}


def test_without_a_prefix_every_active_unexpired_row_is_read(legacy_store) -> None:
    assert _ids(legacy_store) == {"no-expiry", "later", "other-kind", "other-case", "inner"}


def test_a_wildcard_in_the_prefix_is_an_ordinary_character(legacy_store) -> None:
    assert _ids(legacy_store, name_prefix="%") == set()


def test_a_future_expiry_is_kept_and_no_expiry_stays_none(legacy_store) -> None:
    rows = {row["id"]: row for row in _read_active_rows(legacy_store, name_prefix=CONNECTOR_NAME_PREFIX)}
    kept = {
        row_id: _build_secret_grant(row, b"v", uuid.uuid4(), bytes(32))[0].expires_at for row_id, row in rows.items()
    }
    assert kept == {"no-expiry": None, "later": parse_utc_iso(_FUTURE)}


def test_an_expiry_that_is_not_a_date_is_counted_and_reported_as_failed(legacy_store, monkeypatch) -> None:
    conn = sqlite3.connect(legacy_store)
    conn.execute(
        "INSERT INTO secrets (id, name, expires_at, is_active) VALUES (?,?,?,?)",
        ("bad-expiry", "connector:g:auth", "next week", 1),
    )
    conn.commit()
    conn.close()

    async def nothing_imported(_session) -> set[str]:
        return set()

    monkeypatch.setattr(importer, "_existing_markers", nothing_imported)
    run = importer.import_sqlite_secrets(
        None, sqlite_path=legacy_store, fernet=None, root_key=bytes(32), name_prefix=CONNECTOR_NAME_PREFIX
    )

    report = asyncio.run(run)  # no row here has an owner, so none reaches the session or the key

    assert report.total == 3
    assert "bad-expiry: expiry is not a date" in report.failed and len(report.failed) == 3
