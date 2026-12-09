# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``file_db_url`` keeps the whole temp path as the database file (#16920)."""

from pathlib import Path

from testkit.sqlite_file_db import file_db_url


def test_question_mark_and_hash_in_the_root_stay_in_the_database_path() -> None:
    url = file_db_url(Path("/tmp/review?ci#1"), "a.db")
    assert url.database == "/tmp/review?ci#1/a.db"
    assert not url.query
