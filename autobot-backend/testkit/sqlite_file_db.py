# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one file-backed SQLite URL for test engines (#16920)."""

from pathlib import Path

from sqlalchemy.engine import URL


def file_db_url(tmp_path: Path, name: str = "test.db") -> URL:
    """A per-test file DB. An in-memory SQLite DB lives per connection, so a cancelled read (the single-flight
    read timeout) drops the pooled connection and the next one opens an empty DB without the table.

    A ``URL`` object, not text: ``?`` or ``#`` in the temp root would otherwise be parsed as a query."""
    return URL.create("sqlite+aiosqlite", database=str(tmp_path / name))
