# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Migration: the acceptance column of audit_chain_anchors (#23983)

The shared ``AuditChainAnchor`` model gained ``acceptance``, and the SLM maps the same model onto its
``slm_users`` database. Mirrors the backend's Alembic revision ``20261227_142``. Nothing writes an acceptance
in this database yet: the SLM chain has no scheduled verification (#23981).

NO DATA REWRITE: one nullable column with no default; no stored row is read or changed. Idempotent. Forward-only:
there is no down path. A missing table defers the migration, so the runner tries it again (#14300).

Run: python3 -m migrations.add_audit_chain_anchors_acceptance
"""

import sys

from autobot_shared.logging_manager import get_logger
from migrations.runner import TARGET_DB_USER_MANAGEMENT
from migrations.utils import add_column_if_not_exists, defer, get_connection, table_exists

logger = get_logger(__name__)

TARGET_DB = TARGET_DB_USER_MANAGEMENT
_TABLE = "audit_chain_anchors"


def migrate(db_url: str) -> None:
    """Add the ``acceptance`` column (#23983)."""
    logger.info("Running migration: add_audit_chain_anchors_acceptance")
    conn = get_connection(db_url)
    try:
        cursor = conn.cursor()
        if not table_exists(cursor, _TABLE):
            defer(f"{_TABLE}: acceptance column")
            return
        add_column_if_not_exists(cursor, _TABLE, "acceptance", "JSONB")
        conn.commit()
    finally:
        conn.close()
    logger.info("Migration complete: audit_chain_anchors has the acceptance column")


if __name__ == "__main__":
    from migrations.runner import get_user_management_db_url

    db_url = sys.argv[1] if len(sys.argv) > 1 else get_user_management_db_url()
    migrate(db_url)
