# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Copy one database in use through SQLite's backup API (#24151): ``- <source> <target>``.

Run as the service user, from stdin (``transcriber_store_common.copy_database``): the folder the tool is in is
root's alone. Standard library only.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
from urllib.parse import quote


def snapshot_database(source: str, target: str) -> None:
    os.umask(0o077)
    uri = f"file:{quote(source)}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as live:  # sqlite-defaults: the store in use, only read
        with contextlib.closing(sqlite3.connect(target)) as copy:  # sqlite-defaults: filled by the backup API
            live.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")  # no side files: opening the copy must not add any


if __name__ == "__main__":
    try:
        snapshot_database(*sys.argv[1:3])
    except (sqlite3.Error, OSError) as exc:
        sys.stdout.write(f"{exc}\n")
        sys.exit(1)
