# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Migration: add the timestamps of role_permissions and audit_logs where an earlier run did not (#14654)

``add_role_permission_audit_log_timestamps`` (#12647) looked for its tables in the main SLM database until #14300
sent it to the user_management database. It found no table there, changed nothing, and the runner of that time
recorded it as applied. Such an installation never tried it again, so every audit row that the SLM's user services
wrote was refused: ``column audit_logs.updated_at does not exist``.

This entry runs the same change under a name no installation has recorded yet. It adds only the columns that are
missing. An existing row keeps its values, and gets the time of the migration in the new columns. The old record
stays as it is. A missing table defers the entry, so the runner tries it again (#14300).

Run: python3 -m migrations.repair_role_permission_audit_log_timestamps
"""

import sys

from autobot_shared.logging_manager import get_logger
from migrations import add_role_permission_audit_log_timestamps as timestamps
from migrations.runner import TARGET_DB_USER_MANAGEMENT

logger = get_logger(__name__)

TARGET_DB = TARGET_DB_USER_MANAGEMENT


def migrate(db_url: str) -> None:
    """Add the missing created_at/updated_at columns (#14654)."""
    logger.info("Running migration: repair_role_permission_audit_log_timestamps")
    timestamps.migrate(db_url)


if __name__ == "__main__":
    from migrations.runner import get_user_management_db_url

    migrate(sys.argv[1] if len(sys.argv) > 1 else get_user_management_db_url())
