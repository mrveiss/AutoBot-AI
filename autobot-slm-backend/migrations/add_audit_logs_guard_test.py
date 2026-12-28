# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's audit guard migration: what it runs, and that a missing table defers it (#22004).

What the triggers refuse is checked against PostgreSQL in ``.github/workflows/slm-migration-gate.yml``.
"""

import importlib.util
import pathlib
from unittest.mock import MagicMock

import pytest

pytest.importorskip("psycopg2")

from autobot_shared.audit_chain_guard import INSTALL_STATEMENTS  # noqa: E402 -- after the driver check
from migrations import utils  # noqa: E402

_PATH = pathlib.Path(__file__).with_name("add_audit_logs_guard.py")


@pytest.fixture
def migration():
    spec = importlib.util.spec_from_file_location("_audit_logs_guard_migration", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    utils.reset_deferrals()
    yield module
    utils.reset_deferrals()


def _run(migration, monkeypatch, tables: set[str]) -> MagicMock:
    conn = MagicMock()
    monkeypatch.setattr(migration, "get_connection", lambda _url: conn)
    monkeypatch.setattr(migration, "table_exists", lambda _cursor, table: table in tables)
    migration.migrate("unused")
    return conn


def _executed(conn: MagicMock) -> list[str]:
    return [call.args[0] for call in conn.cursor.return_value.execute.call_args_list]


def test_it_installs_the_shared_statements_and_commits(migration, monkeypatch) -> None:
    conn = _run(migration, monkeypatch, {"audit_logs", "audit_chain_anchors"})
    assert _executed(conn) == list(INSTALL_STATEMENTS)
    conn.commit.assert_called_once_with()
    conn.close.assert_called_once_with()
    assert utils.deferrals() == []


@pytest.mark.parametrize("present", ["audit_logs", "audit_chain_anchors"])
def test_a_missing_table_defers_it_instead_of_recording_it_as_applied(migration, monkeypatch, present) -> None:
    conn = _run(migration, monkeypatch, {present})
    assert _executed(conn) == []
    conn.commit.assert_not_called()
    conn.close.assert_called_once_with()
    assert len(utils.deferrals()) == 1


def test_it_runs_on_the_user_management_database_after_the_chain_migration(migration) -> None:
    from migrations.runner import MIGRATIONS, TARGET_DB_USER_MANAGEMENT

    assert migration.TARGET_DB == TARGET_DB_USER_MANAGEMENT
    assert MIGRATIONS.index("add_audit_logs_guard") > MIGRATIONS.index("add_audit_logs_chain_columns")
