# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Migration: Add slm_pending_backend_copy_deletes (#23200).

One row per main-backend key copy that a committed LLM-settings save asked to delete and that has not
been deleted yet (see models/pending_backend_copy_delete.py). Idempotent: skipped when the table exists.
Reversible: removing the table loses only the list of pending deletes; nothing references it.
"""

from autobot_shared.logging_manager import get_logger
from migrations.utils import get_connection, table_exists

logger = get_logger(__name__)

_CREATE_TABLE = """
    CREATE TABLE slm_pending_backend_copy_deletes (
        id SERIAL PRIMARY KEY,
        copy_id VARCHAR(36) NOT NULL UNIQUE,
        provider_name VARCHAR(255) NOT NULL,
        actor VARCHAR(255),
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error VARCHAR(255),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        last_attempt_at TIMESTAMPTZ
    )
"""


def migrate(db_url: str) -> None:
    """Add slm_pending_backend_copy_deletes (#23200)."""
    conn = get_connection(db_url)
    cursor = conn.cursor()
    if table_exists(cursor, "slm_pending_backend_copy_deletes"):
        logger.info("slm_pending_backend_copy_deletes table already exists")
        conn.close()
        return
    cursor.execute(_CREATE_TABLE)
    logger.info("Created slm_pending_backend_copy_deletes table")
    conn.commit()
    conn.close()
