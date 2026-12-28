# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every audio file name that some transcriber database on this host names (#23906, #17038). All BLOCKING.

A file is a leftover only when no database names it. A host can hold several (an old and a new store, a staged or
set-aside copy, an explicitly placed file), and the upload directory can be shared by them. So all are read, each
read-only, and a database that cannot be read, or an empty or missing one in use, answers nothing at all.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from autobot_shared.ssot_config import config
from services.transcriber_store_transfer import aside_path, store_staging_dir
from transcriber.upload_security import (
    TRANSCRIBER_DATA_SUBDIR,
    TRANSCRIBER_DB_NAME,
    active_store_dir,
    legacy_data_dir,
    transcriber_data_dir,
    transcriber_db_path,
)

#: Where the first release of the transcriber kept its database, under base_dir.
_FIRST_DATABASE = "data/transcriber.db"
#: Fixed statements per table that names audio files; the last is the first release's table.
_NAMING_SQL = {
    "recordings": "SELECT filepath FROM recordings",
    "files_to_remove": "SELECT path FROM files_to_remove",
    "transcriber_recording": "SELECT file_path FROM transcriber_recording",
}


class ReferencesUnknown(Exception):
    """What the databases name cannot be told, so no file may be called a leftover. The message holds no path."""


def known_database_paths() -> list[Path]:
    """Every place a transcriber database of this host may be, whether or not one is there."""
    new, default = transcriber_data_dir(), (config.path.data_path / TRANSCRIBER_DATA_SUBDIR).resolve()
    stores = [active_store_dir(), legacy_data_dir()]
    for store in (new, default):
        stores += [store, store_staging_dir(store), aside_path(store)]
    paths = [transcriber_db_path(), *(store / TRANSCRIBER_DB_NAME for store in stores)]
    paths.append(config.path.resolve(_FIRST_DATABASE))
    return list(dict.fromkeys(path.resolve() for path in paths))


def _is_there(path: Path) -> bool:
    """False only when there is no file; a database that cannot even be looked at is not an absent one."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise ReferencesUnknown(f"a transcriber database cannot be looked at: {type(exc).__name__}") from exc
    return True


def _read(db_file: Path) -> tuple[set[str], int]:
    """``(file names, recordings held)``; opened read-only (SQLite may still add its own side files)."""
    try:
        conn = sqlite3.connect(f"{db_file.as_uri()}?mode=ro", uri=True)  # sqlite-defaults: read-only, only selects
        try:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            names, held = set(), 0
            for table, sql in _NAMING_SQL.items():
                if table not in tables:
                    continue
                rows = conn.execute(sql).fetchall()
                names.update(os.path.basename(str(row[0])) for row in rows if row[0])
                held += 0 if table == "files_to_remove" else len(rows)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise ReferencesUnknown(f"a transcriber database cannot be read: {type(exc).__name__}") from exc
    return names, held


def _locations() -> tuple[Path, list[Path]]:
    """``(the database in use, every known place)``; finding the store in use reads databases too."""
    try:
        return transcriber_db_path().resolve(), known_database_paths()
    except (sqlite3.Error, OSError) as exc:
        raise ReferencesUnknown(f"the transcriber database cannot be located: {type(exc).__name__}") from exc


def referenced_names() -> set[str]:
    """The base names of all audio files any database names; raises :class:`ReferencesUnknown`."""
    in_use, known = _locations()
    if not _is_there(in_use):
        raise ReferencesUnknown("the transcriber database is not there")
    names, held = _read(in_use)
    if not held:
        raise ReferencesUnknown("the transcriber database holds no recording")
    for other in known:
        if other != in_use and _is_there(other):
            names |= _read(other)[0]
    return names
