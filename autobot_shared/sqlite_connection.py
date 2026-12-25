# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The one place SQLite connection pragmas are set (#22328).

The rule, held by ``repo_tests/sqlite_pragmas_one_home_test.py`` (#23400): a production ``sqlite3.connect`` or
``aiosqlite.connect`` applies this set to its connection in the same function (``apply_sqlite_pragmas``,
``apply_sqlite_pragmas_async``), goes through ``connect_sqlite``, or carries ``# sqlite-defaults: <reason>`` on the
call or directly above it. A marked connection stays on SQLite's defaults on purpose: a database AutoBot does not
own, one that is copied as a single file, or one where these settings would change durability or what a delete does.

This set can lose the last commits on a power loss (``synchronous = NORMAL`` with WAL). The secrets store, the
security audit logs (secrets, A2A trust), events not yet delivered anywhere else and operator decisions must keep
FULL, so their connections stay marked. State that is rebuilt, and samples where the next cycle records a persisting
condition again (host monitoring and its alerts), may use NORMAL. Two stores of user data already run on this set, so
a power loss can cost them their last commits: ``conversation_files.db``, access log included, and the transcriber's.

``cache_size`` is negative: SQLite reads a negative value as KiB of memory, so -64000 is about 64 MB whatever the
page size. A positive value is a page count whose memory depends on the page size (10000 pages is about 40 MB at the
default 4 KiB), which is why the former pool value of 10000 and the migration's -64000 were not the same cache.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_JOURNAL_MODES = frozenset({"DELETE", "TRUNCATE", "PERSIST", "MEMORY", "WAL", "OFF"})
_SYNCHRONOUS = frozenset({"OFF", "NORMAL", "FULL", "EXTRA"})
_TEMP_STORES = frozenset({"DEFAULT", "FILE", "MEMORY"})


def _choice(var: str, allowed: frozenset) -> str:
    """Return the env value upper-cased; an unknown one raises, since a pragma value cannot be bound."""
    value = str(env(var)).strip().upper()
    if value not in allowed:
        raise ValueError(f"{var}={value!r} is not valid; expected one of {sorted(allowed)}")
    return value


SQLITE_JOURNAL_MODE = _choice("AUTOBOT_SQLITE_JOURNAL_MODE", _JOURNAL_MODES)
SQLITE_SYNCHRONOUS = _choice("AUTOBOT_SQLITE_SYNCHRONOUS", _SYNCHRONOUS)
SQLITE_TEMP_STORE = _choice("AUTOBOT_SQLITE_TEMP_STORE", _TEMP_STORES)
SQLITE_CACHE_SIZE = int(env("AUTOBOT_SQLITE_CACHE_SIZE"))
SQLITE_MMAP_SIZE = int(env("AUTOBOT_SQLITE_MMAP_SIZE"))

# The single pragma set. Values are validated or integer, never free text, so they are safe to interpolate.
SQLITE_PRAGMAS: tuple[str, ...] = (
    "PRAGMA foreign_keys = ON",
    f"PRAGMA journal_mode = {SQLITE_JOURNAL_MODE}",
    f"PRAGMA synchronous = {SQLITE_SYNCHRONOUS}",
    f"PRAGMA cache_size = {SQLITE_CACHE_SIZE}",
    f"PRAGMA temp_store = {SQLITE_TEMP_STORE}",
    f"PRAGMA mmap_size = {SQLITE_MMAP_SIZE}",
)


def apply_sqlite_pragmas(conn: sqlite3.Connection) -> None:
    """Apply the canonical pragma set to a sync connection."""
    for statement in SQLITE_PRAGMAS:
        conn.execute(statement)


def connect_sqlite(database: str | Path, **kwargs: Any) -> sqlite3.Connection:
    """Open *database* with the canonical pragma set; a connection the pragmas fail on is closed, not returned."""
    conn = sqlite3.connect(database, **kwargs)
    try:
        apply_sqlite_pragmas(conn)
    except BaseException:
        conn.close()
        raise
    return conn


async def apply_sqlite_pragmas_async(conn: Any) -> None:
    """Apply the canonical pragma set to an ``aiosqlite`` connection."""
    for statement in SQLITE_PRAGMAS:
        await conn.execute(statement)
