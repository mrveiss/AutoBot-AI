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

Two connections that open a database not yet in WAL mode at the same moment can make SQLite refuse one of them at
once, without the wait the connection's timeout gives other statements. Both helpers therefore retry the
journal-mode statement, and only that one, for up to ``AUTOBOT_SQLITE_JOURNAL_RETRY_MS`` (#23871).
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: The database files cleared for this set that a tool may convert by name (#23791); see the module docstring.
SHARED_PRAGMA_DATABASES: frozenset[str] = frozenset({"conversation_files.db", "transcriber.db"})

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
#: How long a refused journal-mode switch is retried, in milliseconds; 0 tries once.
SQLITE_JOURNAL_RETRY_MS = int(env("AUTOBOT_SQLITE_JOURNAL_RETRY_MS"))
_FIRST_RETRY_PAUSE_S = 0.005
_LONGEST_RETRY_PAUSE_S = 0.1

_JOURNAL_STATEMENT = f"PRAGMA journal_mode = {SQLITE_JOURNAL_MODE}"

# The single pragma set. Values are validated or integer, never free text, so they are safe to interpolate.
SQLITE_PRAGMAS: tuple[str, ...] = (
    "PRAGMA foreign_keys = ON",
    _JOURNAL_STATEMENT,
    f"PRAGMA synchronous = {SQLITE_SYNCHRONOUS}",
    f"PRAGMA cache_size = {SQLITE_CACHE_SIZE}",
    f"PRAGMA temp_store = {SQLITE_TEMP_STORE}",
    f"PRAGMA mmap_size = {SQLITE_MMAP_SIZE}",
)


def _is_lock_refusal(exc: sqlite3.OperationalError) -> bool:
    """Whether SQLite reported busy or locked; the low byte is the primary code of an extended one."""
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _retry_pauses(started: float) -> Iterator[float]:
    """The seconds to wait before each retry; it ends ``SQLITE_JOURNAL_RETRY_MS`` after *started*.

    *started* is taken before the first attempt: SQLite can also wait out the connection's timeout before it
    refuses, and an attempt that has already waited that long is not repeated.
    """
    deadline = started + SQLITE_JOURNAL_RETRY_MS / 1000
    pause = _FIRST_RETRY_PAUSE_S
    while (left := deadline - time.monotonic()) > 0:
        yield min(pause, left)
        pause = min(pause * 2, _LONGEST_RETRY_PAUSE_S)


def _pause_after(exc: sqlite3.OperationalError, statement: str, pauses: Iterator[float]) -> float | None:
    """The wait before *statement* is tried again, or ``None`` when *exc* belongs to the caller."""
    if statement != _JOURNAL_STATEMENT or not _is_lock_refusal(exc):
        return None
    return next(pauses, None)


def _execute_pragma(conn: sqlite3.Connection, statement: str) -> None:
    pauses = _retry_pauses(time.monotonic())
    while True:
        try:
            conn.execute(statement)
            return
        except sqlite3.OperationalError as exc:
            pause = _pause_after(exc, statement, pauses)
            if pause is None:
                raise
        time.sleep(pause)


async def _execute_pragma_async(conn: Any, statement: str) -> None:
    pauses = _retry_pauses(time.monotonic())
    while True:
        try:
            await conn.execute(statement)
            return
        except sqlite3.OperationalError as exc:
            pause = _pause_after(exc, statement, pauses)
            if pause is None:
                raise
        await asyncio.sleep(pause)


def apply_sqlite_pragmas(conn: sqlite3.Connection) -> None:
    """Apply the canonical pragma set to a sync connection; a lock on the journal-mode switch is retried."""
    for statement in SQLITE_PRAGMAS:
        _execute_pragma(conn, statement)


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
    """:func:`apply_sqlite_pragmas` for an ``aiosqlite`` connection; the event loop runs on while it waits."""
    for statement in SQLITE_PRAGMAS:
        await _execute_pragma_async(conn, statement)
