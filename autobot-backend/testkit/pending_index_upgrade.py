# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Run a revision that builds its indexes with ``migrations.pending_unique`` on SQLite (#23552, #23716, #22655).

The revisions only act on PostgreSQL. Here their statements run on an in-memory SQLite table in SQLite's own
spelling, so a test can insert rows and see which ones the new indexes stop.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import sqlalchemy as sa

from autobot_shared.testkit.module_loader import load_module_from_path

_VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"


def load_revision(filename: str) -> ModuleType:
    """The revision module *filename*; its name starts with a digit, so no import statement reaches it."""
    return load_module_from_path(f"pending_index_{Path(filename).stem}", _VERSIONS / filename, register=False)


@contextmanager
def approvals_table() -> Iterator[sa.Connection]:
    """An in-memory database with the columns of ``approvals`` the indexes read."""
    engine = sa.create_engine("sqlite://")  # canonical: ignore py-adhoc-db-engine
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE approvals (id TEXT, status TEXT, created_at TEXT, context JSON)"))
        yield connection
    engine.dispose()


def row_created_at(second: int) -> str:
    return (datetime(2026, 1, 1) + timedelta(seconds=second)).isoformat(sep=" ", timespec="microseconds")


def insert_pending(conn: sa.Connection, row_id: int, action: str, **context: str) -> None:
    """One pending proposal; a higher *row_id* is a later one."""
    conn.execute(
        sa.text("INSERT INTO approvals VALUES (:id, 'pending', :created, :context)"),
        {
            "id": f"00000000-0000-0000-0000-{row_id:012d}",
            "created": row_created_at(row_id),
            "context": json.dumps({"action": action, **context}),
        },
    )


def stored_rows(conn: sa.Connection) -> list[tuple]:
    return [tuple(row) for row in conn.execute(sa.text("SELECT * FROM approvals ORDER BY id"))]


def _sqlite_sql(sql: str) -> str:
    """This SQLite predates ``->>``, typed literals and ``::``: the same path, constant and column in its spelling."""
    sql = re.sub(r"context ->>? '(\w+)'", r"json_extract(context, '$.\1')", sql).replace("::text", "")
    return re.sub(r"TIMESTAMP(?:TZ)? ('[^']*')", r"\1", sql)


def _run_on(conn: sa.Connection, statement: Any) -> Any:
    sql = str(statement)
    if sql.startswith("LOCK TABLE"):
        return None
    result = conn.execute(sa.text(_sqlite_sql(sql)))
    if "max(created_at)" not in sql:
        return result
    count, newest = result.one()  # the PostgreSQL drivers return a datetime; SQLite returns its text
    return SimpleNamespace(one=lambda: (count, newest and datetime.fromisoformat(newest)))


def run_upgrade(mod: ModuleType, conn: sa.Connection, monkeypatch: Any) -> dict[str, str]:
    """Run *mod*'s upgrade on *conn*; returns each index's predicate as the migration wrote it."""
    predicates: dict[str, str] = {}

    def create_index(name: str, table: str, columns: list, *, unique: bool, postgresql_where: Any) -> None:
        predicates[name] = str(postgresql_where)
        keys = ", ".join(_sqlite_sql(str(column)) for column in columns)
        kind = "UNIQUE INDEX" if unique else "INDEX"
        conn.execute(sa.text(f"CREATE {kind} {name} ON {table} ({keys}) WHERE {_sqlite_sql(predicates[name])}"))

    bind = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"), execute=lambda statement: _run_on(conn, statement)
    )
    monkeypatch.setattr(mod.op, "get_bind", lambda: bind)
    monkeypatch.setattr(mod.op, "create_index", create_index)
    monkeypatch.setattr(mod, "has_table", lambda _table: True)
    monkeypatch.setattr(mod, "has_index", lambda _table, _index: False)
    mod.upgrade()
    return predicates
