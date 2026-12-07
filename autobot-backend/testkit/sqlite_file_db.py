# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one file-backed SQLite URL for test engines (#16920)."""

from pathlib import Path


def file_db_url(tmp_path: Path, name: str = "test.db") -> str:
    """A per-test file DB. An in-memory SQLite DB lives per connection, so a cancelled read (the single-flight
    read timeout) drops the pooled connection and the next one opens an empty DB without the table."""
    return f"sqlite+aiosqlite:///{tmp_path / name}"
