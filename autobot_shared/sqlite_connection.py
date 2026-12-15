# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The one place SQLite connection pragmas are set (#22328).

Every SQLite connection path calls ``apply_sqlite_pragmas`` (sync) or ``apply_sqlite_pragmas_async`` (aiosqlite),
so the same database gets the same settings whichever path opened it.

``cache_size`` is negative: SQLite reads a negative value as KiB of memory, so -64000 is about 64 MB whatever the
page size. A positive value is a page count whose memory depends on the page size (10000 pages is about 40 MB at the
default 4 KiB), which is why the former pool value of 10000 and the migration's -64000 were not the same cache.
"""

from __future__ import annotations

import sqlite3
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


async def apply_sqlite_pragmas_async(conn: Any) -> None:
    """Apply the canonical pragma set to an ``aiosqlite`` connection."""
    for statement in SQLITE_PRAGMAS:
        await conn.execute(statement)
