# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The timestamps reach a user database whose earlier migration was recorded without having run (#14654).

The same case runs against PostgreSQL in ``.github/workflows/slm-migration-gate.yml``.
"""

import re
from unittest.mock import MagicMock

import pytest

pytest.importorskip("psycopg2")

from migrations import add_role_permission_audit_log_timestamps as timestamps  # noqa: E402 -- after the driver check
from migrations import runner, utils  # noqa: E402

_NAME = "repair_role_permission_audit_log_timestamps"
_ADDED = {("role_permissions", "created_at"), ("role_permissions", "updated_at"), ("audit_logs", "updated_at")}


class _UserDatabase:
    """The user database as the migration sees it: which columns each table has, and what was executed."""

    def __init__(self, tables: dict[str, set[str]]):
        self.tables = tables
        self.changes: list[str] = []
        self._rows: list[tuple] = []

    def answer(self, sql: str, params: tuple = ()) -> None:
        if "information_schema.tables" in sql:
            self._rows = [(params[0] in self.tables,)]
        elif "information_schema.columns" in sql:
            self._rows = [(name,) for name in self.tables.get(params[0], ())]
        else:
            self.changes.append(sql)
            table, column = re.match(r"ALTER TABLE (\w+) ADD COLUMN (\w+) ", sql).groups()
            self.tables[table].add(column)

    def cursor(self) -> MagicMock:
        return MagicMock(execute=self.answer, fetchone=lambda: self._rows[0], fetchall=lambda: self._rows)


@pytest.fixture
def run(monkeypatch):
    """Start the runner on an installation that recorded every earlier migration; returns what it records now."""

    def _run(database: _UserDatabase, applied: list[str]) -> list[str]:
        opened = []
        monkeypatch.setattr(runner, "get_connection", lambda *_args, **_kwargs: MagicMock())
        monkeypatch.setattr(runner, "ensure_migrations_table", lambda _conn: None)
        monkeypatch.setattr(runner, "get_applied_migrations", lambda _conn: list(applied))
        monkeypatch.setattr(runner, "mark_migration_applied", lambda _conn, name: applied.append(name))
        monkeypatch.setattr(runner, "get_user_management_db_url", lambda: "the user database")
        monkeypatch.setattr(
            timestamps, "get_connection", lambda url: opened.append(url) or MagicMock(cursor=database.cursor)
        )
        before = len(applied)
        assert all(success for _name, success, _message in runner.run_all_migrations("the main database"))
        assert set(opened) <= {"the user database"}
        return applied[before:]

    yield _run
    utils.reset_deferrals()


def _recorded() -> list[str]:
    return [name for name in runner.MIGRATIONS if name != _NAME]


def test_columns_that_a_recorded_migration_never_added_arrive(run) -> None:
    database = _UserDatabase({"role_permissions": {"id"}, "audit_logs": {"id", "created_at"}})
    applied = _recorded()
    assert timestamps.__name__.rsplit(".", 1)[-1] in applied, "the case needs the old record"
    assert run(database, applied) == [_NAME]
    assert {(table, name) for table, names in database.tables.items() for name in names} >= _ADDED
    assert len(database.changes) == len(_ADDED)
    assert run(database, applied) == [] and len(database.changes) == len(_ADDED), "a second start changes nothing"


def test_a_database_that_has_the_columns_is_left_alone(run) -> None:
    """A fresh installation, and one whose earlier migration did run."""
    database = _UserDatabase({"role_permissions": {"created_at", "updated_at"}, "audit_logs": {"updated_at"}})
    assert run(database, _recorded()) == [_NAME]
    assert database.changes == []


@pytest.mark.parametrize("present", [{}, {"audit_logs": {"id"}}])
def test_a_missing_table_keeps_the_entry_pending(run, present) -> None:
    database = _UserDatabase(present)
    applied = _recorded()
    assert run(database, applied) == []
    database.tables.setdefault("audit_logs", {"id"})
    database.tables["role_permissions"] = {"id"}
    assert run(database, applied) == [_NAME], "it runs once the tables are there"
