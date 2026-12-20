# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The filesystem and SQLite work of an approved transcriber-store relocation (#23526, #17038).

Only ``services.transcriber_store_relocation_action`` calls :func:`copy_store`, and only after a human
approved. The old store is COPIED, never moved or deleted: the copy is staged beside the destination,
checked, has its recording paths rewritten, and only then takes the destination's place. Deleting the old
store is a separate approved gate.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from transcriber.upload_security import TRANSCRIBER_DB_NAME

STAGING_SUFFIX = ".relocating"
#: Where an empty, never-used destination store is set aside (renamed, not deleted) when the copy takes its place.
UNUSED_SUFFIX = ".unused-store"
_DB_FILES = frozenset({TRANSCRIBER_DB_NAME, f"{TRANSCRIBER_DB_NAME}-wal", f"{TRANSCRIBER_DB_NAME}-shm"})
_USER_TABLES = ("recordings", "projects")


class StoreRelocationRefused(Exception):
    """The relocation was refused before it changed anything the old store holds."""


@dataclass(frozen=True)
class CopyOutcome:
    files_copied: int
    recordings_rewritten: int


def _db_has_rows(db_file: Path) -> bool:
    """Whether the destination DB holds any recording or project (a missing table or file means none)."""
    if not db_file.exists():
        return False
    conn = sqlite3.connect(f"{db_file.as_uri()}?mode=ro", uri=True)
    try:
        for table in _USER_TABLES:
            try:
                if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():  # nosec B608 -- fixed names
                    return True
            except sqlite3.OperationalError:
                continue  # no such table: the store was never used
    finally:
        conn.close()
    return False


def destination_is_unused(new: Path) -> bool:
    """True when *new* is absent, or only the empty store the backend created at startup (no files, no rows)."""
    if not new.exists():
        return True
    files = [p for p in new.rglob("*") if p.is_file()]
    return all(p.name in _DB_FILES and p.parent == new for p in files) and not _db_has_rows(new / TRANSCRIBER_DB_NAME)


def _check_integrity(db_file: Path) -> None:
    conn = sqlite3.connect(str(db_file))
    try:
        verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()
    if verdict != "ok":
        raise StoreRelocationRefused(f"the copied database failed its integrity check: {verdict}")


def _rewrite_prefix(db_file: Path, old: Path, new: Path) -> int:
    """Rewrite each recording's absolute ``filepath`` from the old store prefix to the new one."""
    old_prefix, new_prefix = f"{old}{os.sep}", f"{new}{os.sep}"
    conn = sqlite3.connect(str(db_file))
    try:
        cur = conn.execute(
            "UPDATE recordings SET filepath = ? || substr(filepath, ?) WHERE substr(filepath, 1, ?) = ?",
            (new_prefix, len(old_prefix) + 1, len(old_prefix), old_prefix),
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return cur.rowcount
    finally:
        conn.close()


def _stage(old: Path, staging: Path, new: Path) -> CopyOutcome:
    shutil.copytree(old, staging, symlinks=True)  # includes the -wal and -shm files
    copied = sum(1 for p in staging.rglob("*") if p.is_file())
    _check_integrity(staging / TRANSCRIBER_DB_NAME)
    rewritten = _rewrite_prefix(staging / TRANSCRIBER_DB_NAME, old, new)
    _check_integrity(staging / TRANSCRIBER_DB_NAME)
    return CopyOutcome(copied, rewritten)


def _refuse_if_blocked(old: Path, new: Path, staging: Path, aside: Path) -> None:
    if not (old / TRANSCRIBER_DB_NAME).is_file():
        raise StoreRelocationRefused("the old store has no transcriber database")
    if not destination_is_unused(new):
        raise StoreRelocationRefused("the new location already holds a used transcriber store")
    if staging.exists() or aside.exists():
        raise StoreRelocationRefused("a staging copy or a set-aside store is already present; resolve it first")


def copy_store(old: Path, new: Path) -> CopyOutcome:
    """Copy *old* to *new*, rewrite recording paths, verify; never touch *old*. Raises ``StoreRelocationRefused``."""
    staging = new.with_name(new.name + STAGING_SUFFIX)
    aside = new.with_name(new.name + UNUSED_SUFFIX)
    _refuse_if_blocked(old, new, staging, aside)
    try:
        outcome = _stage(old, staging, new)
        if new.exists():
            new.rename(aside)  # an empty store the backend created; renamed, not deleted
        staging.rename(new)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)  # our own half-built copy; the old store is untouched
        raise
    return outcome
