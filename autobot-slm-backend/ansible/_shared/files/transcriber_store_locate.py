# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where this host's transcriber keeps its data, asked of the deployed backend code (#24151, #20489).

Sent alone to the backend's interpreter and run as the service user in the backend's folder
(``_shared/tasks/transcriber_store_locate.yml``). It reads the backend's ``.env`` itself, the way systemd's
``EnvironmentFile=`` does: no shell runs it, and no value from it is ever printed. It is the only part that
imports backend code: the service user can write that code, so the parts that run as root
(``transcriber_store_{common,archive,restore}.py``) never do.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

#: ``iterdump`` lines for SQLite's own tables and the schema bookkeeping: rows that do not make a store used.
_BOOKKEEPING = ('INSERT INTO "sqlite_', 'INSERT INTO "_schema_migrations" ')


_ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SPACE = " \t\r"


def _env_value(text: str, at: int) -> tuple[str, int]:
    """The value starting at *at* and where the next line starts, by systemd's quoting and escapes."""
    value, quote, leading, keep = [], "", True, 0  # keep: what trimming of trailing space must leave
    while at < len(text):
        char, at = text[at], at + 1
        if char == "\\" and quote != "'" and at < len(text):
            follower, at = text[at], at + 1
            if follower != "\n":  # an escaped newline continues the line
                value += [char, follower] if quote and follower not in '"\\`$' else [follower]
                keep, leading = len(value), leading and bool(quote)
        elif quote and char == quote:
            quote, leading = "", True
        elif quote:
            value.append(char)
            keep = len(value)
        elif char == "\n":
            break
        elif leading and char in "\"'":
            quote = char
        elif not (leading and char in _SPACE):
            value.append(char)
            leading = False
    end = len(value)
    while end > keep and value[end - 1] in _SPACE:
        end -= 1
    return "".join(value[:end]), at


def read_env_file(text: str) -> dict[str, str]:
    """The assignments of an ``EnvironmentFile=``; comments and lines that are no assignment are left out."""
    found, at = {}, 0
    while at < len(text):
        line_end = text.find("\n", at)
        line_end = len(text) if line_end < 0 else line_end
        line = text[at:line_end].strip(_SPACE)
        if line.startswith(("#", ";")):
            while text[:line_end].endswith("\\") and line_end < len(text):  # a continued comment
                line_end = text.find("\n", line_end + 1)
                line_end = len(text) if line_end < 0 else line_end
            at = line_end + 1
        elif "=" not in line:
            at = line_end + 1
        else:
            equals = text.index("=", at)
            key = text[at:equals].strip(_SPACE)
            value, at = _env_value(text, equals + 1)
            if _ENV_KEY.fullmatch(key):
                found[key] = value
    return found


def _load_env() -> None:
    """Take the backend's settings from ``.env`` here; a host with the code has to have one."""
    try:
        text = Path(".env").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SystemExit(f"the backend's .env cannot be read ({type(exc).__name__}); nothing is located") from None
    os.environ.update(read_env_file(text))


def _any_row(database: Path) -> bool:
    """Whether any user table holds a row; a database that cannot be read is an error, never an empty one."""
    if not database.is_file():
        return False
    with contextlib.closing(sqlite3.connect(database)) as db:  # sqlite-defaults: only read
        db.execute("PRAGMA query_only=ON")
        # The dump names the tables itself, so no statement is built from a name here.
        return any(line.startswith("INSERT INTO ") and not line.startswith(_BOOKKEEPING) for line in db.iterdump())


def _configured_path(setting: str | None) -> Path | None:
    """A path a setting names, resolved as the backend resolves it; None when it is not set."""
    from autobot_shared.ssot_config import config

    return config.path.resolve(setting.strip()).resolve() if (setting or "").strip() else None


def _rows(database: Path) -> tuple[bool, bool]:
    """``(holds a row, is corrupt)``; one that is locked or cannot be opened is an error, never either."""
    from services.transcriber_store_transfer import db_has_rows

    try:
        return db_has_rows(database) or _any_row(database), False
    except sqlite3.OperationalError:
        raise
    except sqlite3.DatabaseError:
        return False, True


def _stores(candidates: list[Path], active: Path | None) -> tuple[list[dict], list[str]]:
    """Each place the store can be in, and the databases among them that are corrupt."""
    from services.transcriber_store_transfer import destination_is_unused
    from transcriber.upload_security import TRANSCRIBER_DB_NAME

    listed, corrupt = [], []
    for path in dict.fromkeys(candidates):
        rows, damaged = _rows(path / TRANSCRIBER_DB_NAME)
        corrupt += [str(path / TRANSCRIBER_DB_NAME)] if damaged else []
        unused = not rows and not damaged and destination_is_unused(path)
        listed.append({"path": str(path), "active": path == active, "holds_data": rows, "unused": unused})
    return listed, corrupt


def _active_store() -> Path | None:
    """The store the backend uses; None when a corrupt database keeps it from saying."""
    from transcriber import upload_security as store

    try:
        return store.active_store_dir()
    except sqlite3.OperationalError:
        raise
    except sqlite3.DatabaseError:
        return None  # the corrupt database is listed as corrupt


def locate() -> dict:
    """Every place the store can be in, which of them a setting names, and which hold data."""
    _load_env()  # before the backend's settings are read
    from autobot_shared.env_registry import env
    from autobot_shared.ssot_config import config
    from transcriber import upload_security as store

    active = _active_store()
    default = (config.path.data_path / store.TRANSCRIBER_DATA_SUBDIR).resolve()
    candidates = [active, store.transcriber_data_dir(), store.legacy_data_dir(), default]  # not only the one in use
    stores, corrupt = _stores([path for path in candidates if path], active)
    database, uploads = map(_configured_path, (env("AUTOBOT_TRANSCRIBER_DB_PATH"), config.path.upload_dir))
    has_rows, damaged = _rows(database) if database else (False, False)
    # The data folder setting as the backend reads it: a folder somebody named has to be there.
    data_dir = store.transcriber_data_dir() if store._data_dir_setting() else None
    databases = [str(Path(s["path"]) / store.TRANSCRIBER_DB_NAME) for s in stores]
    return {
        "db_name": store.TRANSCRIBER_DB_NAME,
        "stores": stores,
        "database": str(database) if database else None,
        "database_has_rows": has_rows,
        "corrupt": corrupt + ([str(database)] if damaged else []),
        "uploads": str(uploads) if uploads else None,
        "configured": [str(path) for path in (data_dir, uploads, database) if path],
        "protected": [str(config.path.data_path.resolve()), str(Path(config.path.base_dir).resolve())],
        "databases": databases + ([str(database)] if database else []),
    }


def main() -> int:
    try:
        sys.stdout.write(f"{json.dumps(locate())}\n")
    except SystemExit as stop:  # our own message, which quotes no value
        sys.stdout.write(f"{stop}\n")
        return 1
    except Exception as exc:  # reported, not swallowed: the text of an error may quote a setting's value
        sys.stdout.write(f"the transcriber's store could not be located: {type(exc).__name__}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
