# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Revision 20261225_139 builds both indexes over existing duplicates without touching a row (#23552, #17038)."""

import hashlib
import importlib.util
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from migrations.pending_unique import timestamp_literal

_NAME = "20261225_139_approvals_pending_secret_duplicate_and_category_unique.py"
_SECRET = "uq_approvals_pending_secret_duplicate_cleanup"  # pragma: allowlist secret
_CATEGORY = "uq_approvals_pending_category_stale_ids"


def _migration():
    spec = importlib.util.spec_from_file_location("mig_139_test", Path(__file__).parent / "versions" / _NAME)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sqlite_sql(sql: str) -> str:
    """This SQLite predates ``->>`` and typed literals: the same path and constant in its own spelling."""
    sql = re.sub(r"context ->>? '(\w+)'", r"json_extract(context, '$.\1')", sql)
    return re.sub(r"TIMESTAMP(?:TZ)? ('[^']*')", r"\1", sql)


def _stamp(second: int) -> str:
    return (datetime(2026, 1, 1) + timedelta(seconds=second)).isoformat(sep=" ", timespec="microseconds")


def _insert(conn, row_id: int, action: str, **context) -> None:
    pairs = "".join(f", '{key}', :{key}" for key in context)
    conn.execute(
        sa.text(f"INSERT INTO approvals VALUES (:id, 'pending', :created, json_object('action', '{action}'{pairs}))"),
        {"id": f"00000000-0000-0000-0000-{row_id:012d}", "created": _stamp(row_id), **context},
    )


@pytest.fixture
def conn():
    engine = sa.create_engine("sqlite://")  # canonical: ignore py-adhoc-db-engine
    with engine.begin() as connection:
        connection.connection.driver_connection.create_function(
            "jsonb_hash_extended",
            2,
            lambda value, _seed: int.from_bytes(hashlib.sha256(str(value).encode()).digest()[:7], "big"),
            deterministic=True,
        )
        connection.execute(sa.text("CREATE TABLE approvals (id TEXT, status TEXT, created_at TEXT, context JSON)"))
        yield connection


def _upgrade(mod, conn, monkeypatch) -> dict[str, str]:
    """Run the upgrade on *conn*; returns each index's predicate as the migration wrote it."""
    predicates: dict[str, str] = {}

    def execute(statement):
        sql = str(statement)
        if sql.startswith("LOCK TABLE"):
            return None
        result = conn.execute(sa.text(_sqlite_sql(sql)))
        if "max(created_at)" not in sql:
            return result
        count, newest = result.one()  # the PostgreSQL drivers return a datetime; SQLite returns its text
        return SimpleNamespace(one=lambda: (count, newest and datetime.fromisoformat(newest)))

    def create_index(name, table, columns, *, unique, postgresql_where):
        predicates[name] = str(postgresql_where)
        keys = ", ".join(_sqlite_sql(str(column)) for column in columns)
        where = _sqlite_sql(predicates[name])
        conn.execute(sa.text(f"CREATE UNIQUE INDEX {name} ON {table} ({keys}) WHERE {where}"))

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), execute=execute)
    monkeypatch.setattr(mod.op, "get_bind", lambda: bind)
    monkeypatch.setattr(mod.op, "create_index", create_index)
    monkeypatch.setattr(mod, "has_table", lambda _t: True)
    monkeypatch.setattr(mod, "has_index", lambda _t, _i: False)
    mod.upgrade()
    return predicates


def _rows(conn) -> list[tuple]:
    return [tuple(row) for row in conn.execute(sa.text("SELECT * FROM approvals ORDER BY id"))]


def test_the_revision_chains_after_the_previous_head_and_is_a_baseline_marker() -> None:
    from migrations.baseline import INDEX_MARKERS

    mod = _migration()
    assert (mod.revision, mod.down_revision) == ("20261225_139", "20261222_138")
    assert INDEX_MARKERS["20261225_139"] == (("approvals", _SECRET), ("approvals", _CATEGORY))


def test_existing_duplicates_do_not_fail_the_upgrade_and_no_row_changes(conn, monkeypatch) -> None:
    for row_id in (1, 2, 3):
        _insert(conn, row_id, "secret_duplicate_cleanup", group_digest="dup")
    for row_id in (4, 5):
        _insert(conn, row_id, "category_stale_ids_drop", category_id="c", fact_ids='["f"]')
    before = _rows(conn)

    predicates = _upgrade(_migration(), conn, monkeypatch)

    assert _rows(conn) == before
    assert predicates[_SECRET].endswith(f"AND created_at > TIMESTAMP '{_stamp(3)}'")
    _insert(conn, 6, "secret_duplicate_cleanup", group_digest="dup")  # the old rows are outside the index
    with pytest.raises(IntegrityError):
        _insert(conn, 7, "secret_duplicate_cleanup", group_digest="dup")  # two new ones are still stopped


@pytest.mark.parametrize("copies", [3, 400])
def test_the_predicate_does_not_grow_with_the_duplicates(conn, monkeypatch, copies) -> None:
    for row_id in range(1, copies + 1):
        _insert(conn, row_id, "secret_duplicate_cleanup", group_digest="dup")

    predicate = _upgrade(_migration(), conn, monkeypatch)[_SECRET]

    expected = (
        "status = 'pending' AND context ->> 'action' = 'secret_duplicate_cleanup' "
        f"AND created_at > TIMESTAMP '{_stamp(copies)}'"
    )
    assert predicate == expected and len(predicate) < 200


@pytest.mark.parametrize(
    "value, literal",
    [
        (datetime(2026, 1, 2, 3, 4, 5, 6), "TIMESTAMP '2026-01-02 03:04:05.000006'"),
        (
            datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=2))),
            "TIMESTAMPTZ '2026-01-02 01:04:05.000000+00:00'",
        ),
    ],
)
def test_the_cutoff_is_a_constant_of_the_columns_type(value, literal) -> None:
    assert timestamp_literal(value) == literal


def test_one_pending_proposal_per_key_and_other_batches_stay_free(conn, monkeypatch) -> None:
    predicates = _upgrade(_migration(), conn, monkeypatch)
    assert "created_at" not in predicates[_SECRET] + predicates[_CATEGORY]
    _insert(conn, 1, "category_stale_ids_drop", category_id="c", fact_ids='["a"]')
    _insert(conn, 2, "category_stale_ids_drop", category_id="c", fact_ids='["b"]')
    _insert(conn, 3, "secret_duplicate_cleanup", group_digest="g")
    _insert(conn, 4, "secret_duplicate_cleanup", group_digest="h")

    with pytest.raises(IntegrityError):
        _insert(conn, 5, "category_stale_ids_drop", category_id="c", fact_ids='["a"]')
