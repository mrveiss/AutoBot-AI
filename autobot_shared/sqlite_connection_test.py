# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The single SQLite pragma set (#22328)."""

import importlib
import sqlite3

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
