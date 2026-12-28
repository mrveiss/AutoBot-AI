# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Migration: Add slm_backend_copy_tombstones (#23199).

One row per deleted secret whose possible main-backend copy could not be looked for (see
models/backend_copy_tombstone.py). Idempotent: skipped when the table exists. Reversible only by accepting
that a dropped table makes any such copy readable again through the fallback read.
"""

from autobot_shared.logging_manager import get_logger
from migrations.utils import get_connection, table_exists

logger = get_logger(__name__)

_CREATE_TABLE = """
    CREATE TABLE slm_backend_copy_tombstones (
        key VARCHAR(255) PRIMARY KEY,
        actor VARCHAR(255),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
"""


def migrate(db_url: str) -> None:
    """Add slm_backend_copy_tombstones (#23199)."""
    conn = get_connection(db_url)
    cursor = conn.cursor()
    if table_exists(cursor, "slm_backend_copy_tombstones"):
        logger.info("slm_backend_copy_tombstones table already exists")
        conn.close()
        return
    cursor.execute(_CREATE_TABLE)
    logger.info("Created slm_backend_copy_tombstones table")
    conn.commit()
    conn.close()
