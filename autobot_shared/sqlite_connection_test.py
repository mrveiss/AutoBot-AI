# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The single SQLite pragma set (#22328)."""

import asyncio
import importlib
import sqlite3
import time

import pytest

from autobot_shared import sqlite_connection as mod


def test_default_set_has_one_cache_size_in_kib():
    assert "PRAGMA cache_size = -64000" in mod.SQLITE_PRAGMAS
    assert sum(p.startswith("PRAGMA cache_size") for p in mod.SQLITE_PRAGMAS) == 1


def test_apply_sets_the_pragmas_on_a_connection(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "t.db"))
    mod.apply_sqlite_pragmas(conn)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].upper() == "WAL"
    assert conn.execute("PRAGMA cache_size").fetchone()[0] == -64000
    assert conn.execute("PRAGMA temp_store").fetchone()[0] == 2  # MEMORY
    conn.close()


def test_connect_sqlite_keeps_an_existing_database_readable(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(str(path))  # a rollback-journal database written before the opener existed
    old.execute("CREATE TABLE t (v TEXT)")
    old.execute("INSERT INTO t VALUES ('kept')")
    old.commit()
    old.close()

    conn = mod.connect_sqlite(path)

    assert conn.execute("PRAGMA journal_mode").fetchone()[0].upper() == "WAL"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("SELECT v FROM t").fetchall() == [("kept",)]
    conn.close()


def test_connect_sqlite_closes_a_connection_the_pragmas_fail_on(tmp_path, monkeypatch):
    opened = []

    def fail(conn):
        opened.append(conn)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(mod, "apply_sqlite_pragmas", fail)
    with pytest.raises(sqlite3.OperationalError):
        mod.connect_sqlite(tmp_path / "t.db")
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")


@pytest.mark.asyncio
async def test_async_apply_matches_sync(tmp_path):
    import aiosqlite

    async with aiosqlite.connect(str(tmp_path / "a.db")) as conn:
        await mod.apply_sqlite_pragmas_async(conn)
        async with conn.execute("PRAGMA cache_size") as cur:
            assert (await cur.fetchone())[0] == -64000


def test_env_overrides_cache_size(monkeypatch):
    monkeypatch.setenv("AUTOBOT_SQLITE_CACHE_SIZE", "-1000")
    try:
        assert "PRAGMA cache_size = -1000" in importlib.reload(mod).SQLITE_PRAGMAS
    finally:
        monkeypatch.undo()
        importlib.reload(mod)


@pytest.mark.parametrize(
    "var", ["AUTOBOT_SQLITE_JOURNAL_MODE", "AUTOBOT_SQLITE_SYNCHRONOUS", "AUTOBOT_SQLITE_TEMP_STORE"]
)
def test_invalid_choice_fails_loudly(monkeypatch, var):
    monkeypatch.setenv(var, "NOT_A_MODE; --")
    try:
        with pytest.raises(ValueError, match=var):
            importlib.reload(mod)
    finally:
        monkeypatch.undo()
        importlib.reload(mod)


class _RefusingConnection:
    """Refuses the statement that starts with *refused* until *released* says so; records what ran."""

    def __init__(self, code, released, refused="PRAGMA journal_mode"):
        self.code, self.released, self.refused = code, released, refused
        self.attempts, self.ran = 0, []

    def execute(self, statement):
        if statement.startswith(self.refused):
            self.attempts += 1
            if not self.released(self):
                error = sqlite3.OperationalError("refused")
                error.sqlite_errorcode = self.code
                raise error
        self.ran.append(statement)


class _RefusingAsyncConnection(_RefusingConnection):
    async def execute(self, statement):
        super().execute(statement)


def _apply_sync(conn):
    mod.apply_sqlite_pragmas(conn)


def _apply_async(conn):
    asyncio.run(mod.apply_sqlite_pragmas_async(conn))


_BOTH_FORMS = pytest.mark.parametrize(
    ("connection", "apply"),
    [(_RefusingConnection, _apply_sync), (_RefusingAsyncConnection, _apply_async)],
    ids=["sync", "async"],
)


@_BOTH_FORMS
@pytest.mark.parametrize(
    "code",
    [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_RECOVERY],
    ids=["busy", "locked", "extended"],
)
def test_a_locked_journal_switch_is_tried_again(connection, apply, code):
    """#23871: SQLite refuses the switch at once, so the first attempts fail without the retry."""
    conn = connection(code, released=lambda c: c.attempts > 2)
    apply(conn)
    assert conn.attempts == 3
    assert conn.ran == list(mod.SQLITE_PRAGMAS)


@_BOTH_FORMS
def test_a_lock_that_outlasts_the_limit_reaches_the_caller(connection, apply, monkeypatch):
    monkeypatch.setattr(mod, "SQLITE_JOURNAL_RETRY_MS", 20)
    conn = connection(sqlite3.SQLITE_BUSY, released=lambda c: False)
    with pytest.raises(sqlite3.OperationalError, match="refused"):
        apply(conn)
    assert conn.attempts > 1


@_BOTH_FORMS
def test_an_attempt_that_waited_past_the_limit_is_not_repeated(connection, apply, monkeypatch):
    """SQLite may wait out the connection's timeout itself; the limit counts from before that wait."""
    monkeypatch.setattr(mod, "SQLITE_JOURNAL_RETRY_MS", 10)
    conn = connection(sqlite3.SQLITE_BUSY, released=lambda c: time.sleep(0.03))
    with pytest.raises(sqlite3.OperationalError):
        apply(conn)
    assert conn.attempts == 1


@_BOTH_FORMS
def test_a_limit_of_zero_tries_once(connection, apply, monkeypatch):
    monkeypatch.setattr(mod, "SQLITE_JOURNAL_RETRY_MS", 0)
    conn = connection(sqlite3.SQLITE_BUSY, released=lambda c: False)
    with pytest.raises(sqlite3.OperationalError):
        apply(conn)
    assert conn.attempts == 1


@_BOTH_FORMS
@pytest.mark.parametrize(
    ("code", "refused"),
    [(sqlite3.SQLITE_CORRUPT, "PRAGMA journal_mode"), (sqlite3.SQLITE_BUSY, "PRAGMA synchronous")],
    ids=["another-error", "another-statement"],
)
def test_anything_else_is_not_retried(connection, apply, code, refused):
    conn = connection(code, released=lambda c: False, refused=refused)
    with pytest.raises(sqlite3.OperationalError):
        apply(conn)
    assert conn.attempts == 1


@pytest.mark.asyncio
async def test_the_async_wait_lets_other_work_run():
    """The switch succeeds only once another task has run, which a blocking wait would never allow."""
    ran = asyncio.Event()

    async def other_work():
        ran.set()

    conn = _RefusingAsyncConnection(sqlite3.SQLITE_BUSY, released=lambda c: ran.is_set())
    await asyncio.gather(mod.apply_sqlite_pragmas_async(conn), other_work())
    assert conn.attempts == 2
