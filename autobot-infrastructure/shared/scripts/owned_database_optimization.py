# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Which data files apply_memory_optimizations opens, and how it changes a database (#23791).

A database is changed only when AutoBot owns it, it already runs on the shared
pragma set and it is the file the running code opens.
The secrets store and ChromaDB's files are never opened. The change is
made under an exclusive lock, after a copy taken with SQLite's online backup, and
a failure puts the copy's content back.  The database must already be in WAL mode,
as one that runs on the shared set is: there an open second connection holds a
lock even while idle, so the exclusive lock is refused while anyone uses the file.
Both the copy and the changed database must pass SQLite's integrity check.
"""

import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import repo_root_bootstrap  # noqa: E402 - puts the repo root on sys.path (#22566)

# Before any autobot_shared import: logging looks up ``config``, and without the backend on the path it
# would keep the repository's config folder under that name.
repo_root_bootstrap.add_backend_to_path()

from autobot_shared.runtime_data_paths import runtime_data_dir  # noqa: E402
from autobot_shared.secret_file_names import is_secret_file_name  # noqa: E402
from autobot_shared.sqlite_connection import SHARED_PRAGMA_DATABASES, apply_sqlite_pragmas  # noqa: E402

logger = logging.getLogger(__name__)


class DatabaseOptimizationError(RuntimeError):
    """A database was not optimized; the message says what state it is in."""


def live_data_dir() -> Path:
    """The backend's data folder: the one the running code writes, not one beside these scripts."""
    return runtime_data_dir(repo_root_bootstrap.REPO_ROOT / "autobot-backend" / "data")


def may_read(data_file: Path, data_dir: Path) -> bool:
    """Whether the content of *data_file* may be read: it is under *data_dir*, no secret, nothing of ChromaDB's."""
    target, root = data_file.resolve(), data_dir.resolve()
    if not target.is_relative_to(root) or is_secret_file_name(data_file.name) or is_secret_file_name(target.name):
        return False
    inside = [folder for folder in target.parents if folder.is_relative_to(root)]
    return not any((folder / "chroma.sqlite3").exists() for folder in inside)


def _live_databases() -> set[Path]:
    """Where the code that owns each cleared database opens it."""
    from conversation_file_manager import ConversationFileManager

    return {ConversationFileManager.default_paths()[1].resolve()}


def may_change(db_file: Path) -> bool:
    """Whether *db_file* is a cleared database, under its own name, where its owner opens it."""
    if db_file.is_symlink() or db_file.name not in SHARED_PRAGMA_DATABASES:
        return False
    return db_file.resolve() in _live_databases()


def _hold_exclusively(conn: sqlite3.Connection) -> None:
    """Take the exclusive lock and keep it until the connection closes."""
    conn.execute("PRAGMA locking_mode = EXCLUSIVE")
    conn.execute("BEGIN EXCLUSIVE")
    conn.execute("COMMIT")


def _is_intact(conn: sqlite3.Connection) -> bool:
    return conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def _report_earlier_copies(db_file: Path) -> None:
    """Name the copies an earlier run left beside *db_file*; none of them is touched."""
    left = sorted(db_file.parent.glob(f"{db_file.name}.*backup"))
    for copy in left:
        logger.warning("A copy of %s left by an earlier run is still there: %s", db_file.name, copy)


def _safety_copy(conn: sqlite3.Connection, db_file: Path) -> Path:
    """Copy *conn*'s database, rows still in its -wal file included, to a new file beside it."""
    backup = db_file.with_name(f"{db_file.name}.{datetime.now():%Y%m%d_%H%M%S_%f}.backup")
    os.close(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, db_file.stat().st_mode & 0o777))
    try:
        with closing(sqlite3.connect(backup)) as copy:  # sqlite-defaults: the safety copy, filled by the backup API
            conn.backup(copy)
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    return backup


def _put_back_copy(conn: sqlite3.Connection, backup: Path, journal_mode: str) -> str:
    """Put *backup*'s content and the journal mode back; return what happened, naming the copy."""
    try:
        if conn.in_transaction:
            conn.rollback()
        with closing(sqlite3.connect(backup)) as copy:  # sqlite-defaults: the safety copy, only read
            copy.backup(conn)
        conn.execute(f"PRAGMA journal_mode = {journal_mode}")
    except sqlite3.Error as exc:
        return f"the original was NOT restored ({exc}); its content from before the run is in {backup}"
    return f"the original was restored; a copy from before the run is in {backup}"


def _check_copy(backup: Path) -> None:
    """Raise before anything changes when the safety copy does not pass the integrity check."""
    with closing(sqlite3.connect(backup)) as copy:  # sqlite-defaults: the safety copy, only read
        if not _is_intact(copy):
            raise DatabaseOptimizationError(
                f"the safety copy failed its integrity check: the original was not changed; the copy is {backup}"
            )


def _optimize(conn: sqlite3.Connection) -> None:
    conn.execute("VACUUM")
    conn.execute("ANALYZE")
    apply_sqlite_pragmas(conn)  # the one canonical pragma set (#22328)


def _apply_optimization(conn: sqlite3.Connection, db_file: Path) -> Path:
    """Copy, change and check *db_file* on *conn*; return the copy. A failed change is put back."""
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    if journal_mode != "wal":
        raise DatabaseOptimizationError(f"not in WAL mode ({journal_mode}): the original was not changed")
    backup = _safety_copy(conn, db_file)
    _check_copy(backup)
    try:
        _optimize(conn)
        if not _is_intact(conn):
            raise sqlite3.DatabaseError("the changed database failed its integrity check")
    except Exception as exc:
        state = _put_back_copy(conn, backup, journal_mode)
        raise DatabaseOptimizationError(f"{exc}: {state}") from exc
    return backup


def optimize_owned_database(db_file: Path) -> int:
    """VACUUM, ANALYZE and set the shared pragmas, or leave *db_file* as it was.

    Returns the bytes saved.  Raises :class:`DatabaseOptimizationError` with the
    state the file is in.
    """
    try:
        _report_earlier_copies(db_file)
        size_before = db_file.stat().st_size
        # sqlite-defaults: the shared set is applied last, by _optimize, once a safety copy exists
        with closing(sqlite3.connect(db_file, isolation_level=None)) as conn:
            _hold_exclusively(conn)
            backup = _apply_optimization(conn, db_file)
    except (OSError, sqlite3.Error) as exc:
        raise DatabaseOptimizationError(f"{exc}: the original was not changed") from exc
    try:
        backup.unlink()
        return size_before - db_file.stat().st_size
    except OSError as exc:
        raise DatabaseOptimizationError(f"{exc}: the database was optimized; check for the copy {backup}") from exc
