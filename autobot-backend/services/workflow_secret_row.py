# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Storing a workflow secret over a stored row that nobody can use (#22656).

The secrets table holds one row per name and workflow, and a deleted, expired or ownerless row counts too. Such a
row is replaced here, only inside the store request of a person who may, and in one transaction. The value that
was there is never read, returned, logged or recorded.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Dict

from autobot_shared.time_utils import now_utc
from services.secrets_audit_store import REASON_EXPIRED, record_action

#: The audit action of a replaced row; its details say why the row could not be used.
ACTION_REPLACED = "replaced_unusable"
REASON_DELETED = "deleted"
REASON_NO_OWNER = "no_owner"

# The same "unexpired" rule as the store's own list query.
_SELECT_ROW_SQL = (
    "SELECT id, created_by, is_active, (expires_at IS NULL OR datetime(expires_at) > datetime('now')) "
    "FROM secrets WHERE name = ? AND scope = ? AND chat_id = ?"
)
_REPLACE_ROW_SQL = (
    "UPDATE secrets SET description = ?, secret_type = ?, encrypted_value = ?, created_at = ?, updated_at = ?, "
    "expires_at = NULL, created_by = ?, metadata = NULL, access_count = 0, last_accessed_at = NULL, is_active = 1 "
    "WHERE id = ?"
)


@dataclass(frozen=True)
class NewSecret:
    """What one person stores for one workflow; the value is encrypted already."""

    name: str
    scope: str
    chat_id: str
    secret_type: str
    encrypted_value: str = field(repr=False)
    owner_id: str
    description: str | None = None


def _why_unusable(created_by: str | None, is_active: int, unexpired: int | None) -> str | None:
    """Why nobody can use the row, or ``None`` when its owner still can."""
    if not is_active:
        return REASON_DELETED
    if not created_by:
        return REASON_NO_OWNER
    return None if unexpired else REASON_EXPIRED


def replace_unusable_row(db_path: str, new: NewSecret, workflow_owner_id: str | None) -> Dict | None:
    """Put *new* in the place of an unusable row of its name and workflow; ``None`` when nothing was replaced.

    Allowed to the person the row records, and to *workflow_owner_id*, the owner the stored workflow records
    (``None`` is nobody). A row its owner can still use is never touched. The write lock is taken before the row is
    read, so of two requests at once the second one sees the first one's row.
    """
    conn = sqlite3.connect(db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
    try:
        with conn:  # commits, or rolls back on an error
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(_SELECT_ROW_SQL, (new.name, new.scope, new.chat_id)).fetchone()
            reason = _why_unusable(*row[1:]) if row else None
            if reason is None or not new.owner_id or new.owner_id not in (row[1], workflow_owner_id):
                return None
            return _replace(conn, row[0], new, reason)
    finally:
        conn.close()


def _replace(conn: sqlite3.Connection, secret_id: str, new: NewSecret, reason: str) -> Dict:
    """Write *new* into the row and its audit entry, and return the metadata; the caller commits."""
    now = now_utc().isoformat()
    conn.execute(
        _REPLACE_ROW_SQL,
        (new.description, new.secret_type, new.encrypted_value, now, now, new.owner_id, secret_id),
    )
    record_action(conn.cursor(), secret_id, ACTION_REPLACED, new.owner_id, {"reason": reason})
    return {
        "id": secret_id,
        "name": new.name,
        "description": new.description,
        "secret_type": new.secret_type,
        "scope": new.scope,
        "chat_id": new.chat_id,
        "created_at": now,
        "expires_at": None,
        "replaced": reason,
    }
