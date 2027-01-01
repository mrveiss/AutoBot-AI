# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's ``audit_chain_anchors.acceptance`` migration: the column it adds, and when it defers (#23983)."""

import importlib.util
import pathlib
from unittest.mock import MagicMock

import pytest

pytest.importorskip("psycopg2")

from migrations import utils  # noqa: E402 -- after the driver check

_PATH = pathlib.Path(__file__).with_name("add_audit_chain_anchors_acceptance.py")


@pytest.fixture
def migration():
    spec = importlib.util.spec_from_file_location("_audit_acceptance_migration", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    utils.reset_deferrals()
    yield module
    utils.reset_deferrals()


def _run(migration, monkeypatch, present: bool) -> tuple[MagicMock, MagicMock]:
    conn, add = MagicMock(), MagicMock()
    monkeypatch.setattr(migration, "get_connection", lambda _url: conn)
    monkeypatch.setattr(migration, "table_exists", lambda _cursor, _table: present)
    monkeypatch.setattr(migration, "add_column_if_not_exists", add)
    migration.migrate("unused")
    return conn, add


def test_it_adds_the_nullable_column_and_commits(migration, monkeypatch) -> None:
    conn, add = _run(migration, monkeypatch, present=True)
    add.assert_called_once_with(conn.cursor.return_value, "audit_chain_anchors", "acceptance", "JSONB")
    conn.commit.assert_called_once_with()
    conn.close.assert_called_once_with()
    assert utils.deferrals() == []


def test_a_missing_table_defers_it(migration, monkeypatch) -> None:
    conn, add = _run(migration, monkeypatch, present=False)
    add.assert_not_called()
    conn.commit.assert_not_called()
    conn.close.assert_called_once_with()
    assert len(utils.deferrals()) == 1
