# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Migration: triggers that refuse a change to a chained audit row (#22004)

The SQL and what it refuses are in ``autobot_shared/audit_chain_guard.py``, shared with the backend's Alembic
revision ``20261227_141``. The triggers refuse nothing until ``audit_chain_anchors`` holds a row of kind
``guard``. Nothing writes that row in this database yet: it belongs after a clean verification, and the SLM
chain has no scheduled one (#23981).

NO DATA REWRITE: two functions and four triggers; no stored row is read or changed. Idempotent: the functions
are replaced and a trigger that exists is left alone. Forward-only: there is no down path.

A missing table defers the migration, so the runner tries it again instead of recording it as applied (#14300).
TARGET_DB routes this to the user_management database, the only one that holds ``audit_logs``.

Run: python3 -m migrations.add_audit_logs_guard
"""

import sys

from autobot_shared.audit_chain_guard import ANCHORS_TABLE, INSTALL_STATEMENTS, ROWS_TABLE
from autobot_shared.logging_manager import get_logger
from migrations.runner import TARGET_DB_USER_MANAGEMENT
from migrations.utils import defer, get_connection, table_exists

logger = get_logger(__name__)

TARGET_DB = TARGET_DB_USER_MANAGEMENT


def migrate(db_url: str) -> None:
    """Install the guard's functions and triggers in one transaction (#22004)."""
    logger.info("Running migration: add_audit_logs_guard")
    conn = get_connection(db_url)
    try:
        cursor = conn.cursor()
        missing = [table for table in (ROWS_TABLE, ANCHORS_TABLE) if not table_exists(cursor, table)]
        if missing:
            for table in missing:
                defer(f"{table}: guard triggers")
            return
        for statement in INSTALL_STATEMENTS:
            cursor.execute(statement)
        conn.commit()
    finally:
        conn.close()
    logger.info("Migration complete: audit_logs carries the guard triggers, not in effect yet")


if __name__ == "__main__":
    from migrations.runner import get_user_management_db_url

    db_url = sys.argv[1] if len(sys.argv) > 1 else get_user_management_db_url()
    migrate(db_url)
