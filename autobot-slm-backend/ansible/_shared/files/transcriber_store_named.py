# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which backed-up files a restore may put back without bringing back what a person deleted (#24151, #17038).

A single file missing beside others goes back only when a database names it: the database in use where it stays, the
backed-up one where that one is restored. In a folder that is restored as a whole, a recording the backed-up
database names and the databases do not name now stays out. Root never opens the database in use: the service user
copies it (``transcriber_store_common.copy_database``).
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

import transcriber_store_archive as archive
import transcriber_store_common as common
from transcriber_store_common import BACKUP_SUBDIR, StoreError


def _names(database: Path) -> set[str]:
    return {os.path.realpath(path) for path, _ in archive._named_recordings(database)}


def _is_store_database(kind: str, name: str, entry: dict, places: dict) -> bool:
    return "rows" in entry and (kind == "database" or name == places["db_name"])


def _backed_up_names(manifest: dict, places: dict, backup_path: Path) -> set[str]:
    """Every recording a database of this backup names."""
    found: set[str] = set()
    for part in manifest["parts"]:
        folder = backup_path / BACKUP_SUBDIR / common.safe_name(part["name"])
        for name, entry in part["files"].items():
            if _is_store_database(part["kind"], name, entry, places):
                found |= _names(folder / common.safe_name(name))
    return found


def _restored_databases(targets: list, places: dict, backup_path: Path) -> dict[str, Path]:
    """``where it goes: the backed-up copy`` of every database this restore puts back."""
    found = {}
    for unit, destination in targets:
        folder = backup_path / BACKUP_SUBDIR / common.safe_name(unit["from"])
        for name, entry in unit["files"].items():
            if _is_store_database(unit["kind"], name, entry, places):
                where = destination if unit["kind"] in ("database", "file") else destination / name
                found[str(where)] = folder / common.safe_name(name)
    return found


def _live_names(databases: list[str], reader: tuple[tuple[int, int], Path]) -> tuple[set[str], bool]:
    """``(recordings the databases in use name, one of them could not be read)``."""
    found: set[str] = set()
    for database in databases:
        try:
            with tempfile.TemporaryDirectory(prefix=".transcriber-named-") as scratch:
                copy = Path(scratch) / "copy.db"
                common.copy_database(Path(database), copy, *reader)
                found |= _names(copy)
        except (StoreError, OSError, sqlite3.Error):
            return found, True  # told in the run's output; nothing is put back on a guess
    return found, False


def _wanted(single: bool, path: Path, named: set[str], was: set[str], unreadable: bool) -> bool:
    real = os.path.realpath(path)
    if single:
        return not unreadable and real in named
    return real in named or real not in was


def _told(left: int, unreadable: bool) -> str:
    message = "The database in use cannot be read, so no single missing file is put back. " if unreadable else ""
    if left:
        message += f"{left} backed-up files are not there and no database names them; not put back"
    return message


def only_wanted(
    targets: list, manifest: dict, places: dict, backup_path: Path, reader: tuple[tuple[int, int], Path]
) -> tuple[list, str]:
    """*targets* without the files that are to stay away, and what the run says about those."""
    if all(unit["kind"] == "database" for unit, _ in targets):
        return targets, ""  # no file to judge: no database is opened
    restored = _restored_databases(targets, places, backup_path)
    in_use = [str(Path(store["path"]) / places["db_name"]) for store in places["stores"]]
    in_use += [places["database"]] if places["database"] else []
    staying = [path for path in dict.fromkeys(in_use) if path not in restored and os.path.lexists(path)]
    named, unreadable = _live_names(staying, reader)
    named = named.union(*map(_names, restored.values()))
    was = _backed_up_names(manifest, places, backup_path)
    wanted, left = [], 0
    for unit, destination in targets:
        single = unit["kind"] == "file"
        files = {
            name: entry
            for name, entry in unit["files"].items()
            if unit["kind"] == "database"
            or _wanted(single, destination if single else destination / name, named, was, unreadable)
        }
        left += len(unit["files"]) - len(files)
        if files or not unit["files"]:
            wanted.append(({**unit, "files": files}, destination))
    return wanted, _told(left, unreadable)
