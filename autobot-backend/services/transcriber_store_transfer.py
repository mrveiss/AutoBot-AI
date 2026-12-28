# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The filesystem and SQLite work of a transcriber-store relocation (#23526, #17038).

A relocation never swaps a store inside a running process: the backend holds the destination's database open,
so an approved request only STAGES a verified copy beside it (:func:`stage_store`), and the next backend start
puts it in place BEFORE opening anything (:func:`apply_staged_store`). The old store is COPIED, never moved or
deleted, and an empty destination is set aside by rename, never removed. Deleting the old store is a separate
approved gate.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from autobot_shared.logging_manager import get_logger
from transcriber.upload_security import TRANSCRIBER_DB_NAME

logger = get_logger(__name__)

STAGING_SUFFIX = ".relocating"
#: Where an empty, never-used destination store is set aside (renamed, not deleted) when the copy takes its place.
UNUSED_SUFFIX = ".unused-store"
#: Written last into a staging copy; its presence means the copy was verified. It stays in the placed store.
STAGED_MARKER = ".relocation-staged"
_DB_FILES = frozenset({TRANSCRIBER_DB_NAME, f"{TRANSCRIBER_DB_NAME}-wal", f"{TRANSCRIBER_DB_NAME}-shm"})
#: Not copied file-by-file: the database comes through the sqlite backup API, which folds the WAL in. The marker is
#: ours alone: one found in the old store must never make an unverified copy look staged.
_NOT_COPIED_AT_TOP = _DB_FILES | {f"{TRANSCRIBER_DB_NAME}-journal", STAGED_MARKER}
# Fixed literal statements, never built from a name: nothing is interpolated into SQL (#23520)
_COUNT_SQL = {
    "recordings": "SELECT COUNT(*) FROM recordings",
    "projects": "SELECT COUNT(*) FROM projects",
}


class StoreRelocationRefused(Exception):
    """The relocation was refused before it changed anything the old store holds."""


@dataclass(frozen=True)
class CopyOutcome:
    files_copied: int
    recordings_rewritten: int


def store_staging_dir(new: Path) -> Path:
    """Where the verified copy waits for the next backend start."""
    return new.with_name(new.name + STAGING_SUFFIX)


def aside_path(new: Path) -> Path:
    """Where the empty destination store is set aside when the staged copy takes its place."""
    return new.with_name(new.name + UNUSED_SUFFIX)


def is_staged(new: Path) -> bool:
    """True when a verified copy (the completion marker is present) waits beside *new*."""
    return (store_staging_dir(new) / STAGED_MARKER).is_file()


def staged_approval_id(new: Path) -> str | None:
    """The request whose run made the copy, staged beside *new* or in place at it; None when it names none."""
    for marker in (store_staging_dir(new) / STAGED_MARKER, new / STAGED_MARKER):
        if not marker.is_file():
            continue
        try:
            return json.loads(marker.read_text(encoding="utf-8")).get("approval_id")
        except (OSError, ValueError, AttributeError) as exc:
            logger.warning("The staging marker %s cannot be read: %s", marker.name, type(exc).__name__)
            return None
    return None


def db_has_rows(db_file: Path) -> bool:
    """Whether a store DB holds any recording or project (a missing table or file means none)."""
    if not db_file.exists():
        return False
    return any(_row_counts(db_file).values())


def _row_counts(db_file: Path) -> dict[str, int]:
    """Rows per user table; only a missing table counts as zero, any other database error propagates."""
    conn = sqlite3.connect(str(db_file))  # sqlite-defaults: only counts rows; the live store's journal mode must stay
    counts: dict[str, int] = {}
    try:
        conn.execute("PRAGMA query_only=ON")  # read-only by intent; a plain open also works on a WAL database
        for table, count_sql in _COUNT_SQL.items():
            try:
                counts[table] = conn.execute(count_sql).fetchone()[0]
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc):
                    raise  # a locked or unreadable DB is not an empty one: the swap must not read it as unused
                counts[table] = 0  # no such table: the store was never used
    finally:
        conn.close()
    return counts


def destination_is_unused(new: Path) -> bool:
    """True when *new* is absent, or only the empty store the backend created at startup (no files, no rows)."""
    if not new.exists():
        return True
    files = [p for p in new.rglob("*") if p.is_file()]
    return all(p.name in _DB_FILES and p.parent == new for p in files) and not db_has_rows(new / TRANSCRIBER_DB_NAME)


def _check_integrity(db_file: Path) -> None:
    conn = sqlite3.connect(str(db_file))  # sqlite-defaults: integrity check that must not change the staged file
    try:
        verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()
    if verdict != "ok":
        raise StoreRelocationRefused(f"the copied database failed its integrity check: {verdict}")


def _file_hash(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _copied_files(root: Path) -> list[str]:
    """Relative names of the files under *root* that are copied byte for byte."""
    skipped = {root / name for name in _NOT_COPIED_AT_TOP}
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and p not in skipped)


def _hash_copy(old: Path, staging: Path, names: list[str]) -> dict[str, str]:
    """The hash of each file in *names*, refused when the copy differs from the old store or lacks one."""
    hashes = {}
    for name in names:
        copy = staging / name
        if not copy.is_file() or _file_hash(copy) != _file_hash(old / name):
            raise StoreRelocationRefused(f"the copy of {name} does not match the old store")
        hashes[name] = _file_hash(copy)
    return hashes


def _staged_hashes(staging: Path) -> dict[str, str]:
    """Every file the marker vouches for: the copied ones and the rewritten database."""
    names = [*_copied_files(staging), TRANSCRIBER_DB_NAME]
    return {name: _file_hash(staging / name) for name in names}


def _rewrite_prefix(db_file: Path, old: Path, new: Path) -> int:
    """Rewrite each recording's absolute ``filepath``, and each file listed for removal, to the new store.

    A listed path left in the old store would be removed there, and its copy in the new one forgotten (#23906).
    """
    old_prefix, new_prefix = f"{old}{os.sep}", f"{new}{os.sep}"
    conn = sqlite3.connect(str(db_file))  # sqlite-defaults: one update in the staged copy, then checkpointed below
    try:
        cur = conn.execute(
            "UPDATE recordings SET filepath = ? || substr(filepath, ?) WHERE substr(filepath, 1, ?) = ?",
            (new_prefix, len(old_prefix) + 1, len(old_prefix), old_prefix),
        )
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='files_to_remove'").fetchone():
            conn.execute(
                "UPDATE files_to_remove SET path = ? || substr(path, ?) WHERE substr(path, 1, ?) = ?",
                (new_prefix, len(old_prefix) + 1, len(old_prefix), old_prefix),
            )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return cur.rowcount
    finally:
        conn.close()


def _backup_db(source: Path, target: Path) -> None:
    """A consistent copy of the database through the sqlite backup API: rows still only in the WAL come along."""
    src = sqlite3.connect(str(source))  # sqlite-defaults: the old live store, only read by the backup API
    dst = sqlite3.connect(str(target))  # sqlite-defaults: a new staged file, filled whole by the backup API
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _skip_database_files(old: Path):
    """``copytree`` ignore: the top-level database files are copied by :func:`_backup_db`, not byte for byte."""

    def _ignore(directory: str, names: list[str]) -> list[str]:
        return [n for n in names if n in _NOT_COPIED_AT_TOP] if Path(directory) == old else []

    return _ignore


def _stage(old: Path, staging: Path, new: Path, approval_id: str | None) -> CopyOutcome:
    names = _copied_files(old)  # listed first: every file there now must be in the copy
    shutil.copytree(old, staging, symlinks=True, ignore=_skip_database_files(old))
    _hash_copy(old, staging, names)
    staged_db = staging / TRANSCRIBER_DB_NAME
    _backup_db(old / TRANSCRIBER_DB_NAME, staged_db)
    _check_integrity(staged_db)
    rewritten = _rewrite_prefix(staged_db, old, new)
    _check_integrity(staged_db)
    counts, source_counts = _row_counts(staged_db), _row_counts(old / TRANSCRIBER_DB_NAME)
    if counts != source_counts:
        raise StoreRelocationRefused(f"the copy holds {counts} rows but the old store holds {source_counts}")
    copied = sum(1 for p in staging.rglob("*") if p.is_file())
    marker = {**counts, "files": _staged_hashes(staging), "source": str(old)}
    if approval_id:
        marker["approval_id"] = approval_id  # whose run this is, for a record a restart lost
    (staging / STAGED_MARKER).write_text(json.dumps(marker), encoding="utf-8")  # last: the copy is complete
    return CopyOutcome(copied, rewritten)


def _refuse_symlinks(old: Path) -> None:
    """A staged link would alias the old store or point outside it, so a store holding any link is not staged."""
    for path in old.rglob("*"):
        if path.is_symlink():
            raise StoreRelocationRefused(f"the old store holds a symbolic link, which is not copied: {path}")


def _refuse_overlap(old: Path, new: Path) -> None:
    """Refuse a layout where the old store and any directory staging touches contain one another.

    Staging clears its own leftover and the copy writes beside the destination, so a staging or set-aside
    directory that holds the old store (or sits inside it) would have the old store deleted or copied into itself.
    Sibling directories, the ordinary relocation, never overlap.
    """
    source = old.resolve()
    for target in (new, store_staging_dir(new), aside_path(new)):
        resolved = target.resolve()
        if source == resolved or source in resolved.parents or resolved in source.parents:
            raise StoreRelocationRefused(f"the old store {old} and {target} overlap; nothing was changed")


def _refuse_if_blocked(old: Path, new: Path) -> None:
    if not (old / TRANSCRIBER_DB_NAME).is_file():
        raise StoreRelocationRefused("the old store has no transcriber database")
    _refuse_overlap(old, new)
    if not destination_is_unused(new):
        raise StoreRelocationRefused(
            "the new location already holds a used transcriber store; it is never overwritten, "
            "and any staged copy beside it is left as it is"
        )
    _refuse_symlinks(old)
    if is_staged(new):
        raise StoreRelocationRefused("a verified copy is already staged; it takes effect at the next backend start")
    if aside_path(new).exists():
        raise StoreRelocationRefused("a set-aside store is already present; resolve it first")


@contextmanager
def _staging_lock(new: Path) -> Iterator[None]:
    """Hold a cross-process lock for this destination's staging; a second stager is refused, never waited for.

    An approved gate stays approved while its handler copies, so a second approved gate for the same destination
    can run at once; without this lock it would remove the first handler's live staging directory. The lock file
    sits beside the staging directory, which the swap renames.
    """
    new.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(new.with_name(new.name + STAGING_SUFFIX + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StoreRelocationRefused("another copy to this location is in progress") from None
        yield
    finally:
        os.close(fd)  # closing releases the lock


def stage_store(old: Path, new: Path, approval_id: str | None = None) -> CopyOutcome:
    """Stage a verified copy of *old* beside *new*; never touches *old* or *new*. Raises ``StoreRelocationRefused``.

    The whole step runs under the destination's staging lock. A staging directory without the completion marker
    is then a crashed earlier attempt (no live stager holds the lock): it is our own copy, so it is removed (only
    it) and the copy is made again.
    """
    staging = store_staging_dir(new)
    _refuse_overlap(old, new)  # before the lock: a refused relocation creates no directory and no lock file
    with _staging_lock(new):
        _refuse_if_blocked(old, new)
        if staging.exists():
            shutil.rmtree(staging)  # incomplete (no marker): our own half-built copy, never the old store
        try:
            return _stage(old, staging, new, approval_id)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)  # our own half-built copy; the old store is untouched
            raise


def _verify_staged(staging: Path) -> None:
    """The staged files still hash as recorded, and the database is sound and holds the recorded row counts."""
    staged_db = staging / TRANSCRIBER_DB_NAME
    recorded = json.loads((staging / STAGED_MARKER).read_text(encoding="utf-8"))
    recorded.pop("source", None)
    recorded.pop("approval_id", None)
    if recorded.pop("files", None) != _staged_hashes(staging):
        raise StoreRelocationRefused("the staged files no longer match the hashes recorded when they were staged")
    _check_integrity(staged_db)
    if _row_counts(staged_db) != recorded:
        raise StoreRelocationRefused("the staged database no longer matches the counts recorded when it was staged")


def _swap_into_place(staging: Path, new: Path, aside: Path) -> None:
    """Rename the empty destination aside, then the staged copy into its place; undo the first on failure."""
    moved_aside = False
    try:
        if new.exists():
            new.rename(aside)  # an empty store the backend created; renamed, not deleted
            moved_aside = True
        staging.rename(new)
    except BaseException:
        if moved_aside and not new.exists():
            aside.rename(new)  # the swap failed half way: put the destination back as it was
        raise


def _refuse_other_source(staging: Path, old: Path) -> None:
    """The approval named one old store: a copy staged from it is never replaced with a copy of another."""
    source = json.loads((staging / STAGED_MARKER).read_text(encoding="utf-8")).get("source", str(old))
    if source != str(old):  # a marker from before the source was recorded names none
        raise StoreRelocationRefused(
            f"the staged copy was made from {source}, but the old store is now {old}; both and the copy are left "
            "as they are: restore the setting, or remove the staged copy to be asked again"
        )


def refresh_staged_store(old: Path, new: Path) -> CopyOutcome | None:
    """Copy *old* again before an approved copy takes effect: it stayed in use after staging (#23459).

    Called with no process holding either store. Only our own staging copy is replaced; *old* is never
    touched. If the new copy fails, nothing is staged, *old* stays in use and the relocation is proposed again.
    ``None`` when there was nothing to copy again.
    """
    staging = store_staging_dir(new)
    if not is_staged(new) or not (old / TRANSCRIBER_DB_NAME).is_file() or not destination_is_unused(new):
        return None
    _refuse_other_source(staging, old)
    _refuse_overlap(old, new)
    _refuse_symlinks(old)
    with _staging_lock(new):
        approval_id = staged_approval_id(new)  # the same request's copy, made again
        shutil.rmtree(staging)
        try:
            return _stage(old, staging, new, approval_id)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise


def apply_staged_store(new: Path) -> bool:
    """At backend start, BEFORE the store is opened: put a verified staged copy into an unused destination.

    Returns True when the copy now sits at *new*. When the destination was used after staging, both directories
    are left untouched and the error names both paths. Nothing is proposed again while the destination holds a
    used store (``pending_relocation`` is ``None`` then): a person decides what to do with the staged copy.
    """
    staging, aside = store_staging_dir(new), aside_path(new)
    if not is_staged(new):
        return False
    if not destination_is_unused(new) or (new.exists() and aside.exists()):
        logger.error(
            "A staged transcriber store at %s was NOT applied: the destination %s was used after staging "
            "or a set-aside store is in the way. Both are left untouched and nothing is proposed again until the "
            "destination is unused; resolve the two directories by hand (#23526)",
            staging,
            new,
        )
        return False
    _verify_staged(staging)
    _swap_into_place(staging, new, aside)
    logger.warning("Applied the staged transcriber store: %s is now in place at %s (#23526)", staging.name, new)
    return True
