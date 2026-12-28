# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A by-id, metadata-only read of a connector-bridged secret (#23047).

One SELECT of ``id, name, created_by`` for one active row: no encrypted value is read or decrypted and, unlike
``SecretsService.get_secret``, no access-audit row is written on a miss. It uses the service's own database.
"""

from __future__ import annotations

import sqlite3
from typing import Any


def secret_name_and_owner(service: Any, secret_id: str) -> tuple[str, str] | None:
    """``(name, created_by)`` of the active secret *secret_id* in *service*'s database, else None."""
    conn = sqlite3.connect(service.db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
    try:
        row = conn.execute(
            "SELECT name, created_by FROM secrets WHERE id = ? AND is_active = 1", (secret_id,)
        ).fetchone()
    finally:
        conn.close()
    return (row[0] or "", row[1] or "") if row else None
