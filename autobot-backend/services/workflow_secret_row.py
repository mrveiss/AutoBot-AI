# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may store a workflow secret under a name, decided in the store's own write transaction (#22656).

One person has one unexpired secret per name and workflow. The secrets table holds one row per name and workflow, and
a deleted, expired or ownerless row counts too: such a row is replaced here, only inside the store request of a person
who may. The value that was there is never read, returned, logged or recorded.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Dict, List

from autobot_shared.time_utils import now_utc
from services.secrets_audit_store import REASON_EXPIRED, record_action

#: The audit action of a replaced row; its details say why the row could not be used.
ACTION_REPLACED = "replaced_unusable"
REASON_DELETED = "deleted"
REASON_NO_OWNER = "no_owner"

# The same "unexpired" rule as the store's own list query. No workflow is NULL or empty: the secret for all of them.
_SELECT_ROWS_SQL = (
    "SELECT id, created_by, is_active, (expires_at IS NULL OR datetime(expires_at) > datetime('now')) "
    "FROM secrets WHERE name = ? AND scope = ? AND COALESCE(chat_id, '') = ?"
)
_REPLACE_ROW_SQL = (
    "UPDATE secrets SET description = ?, secret_type = ?, encrypted_value = ?, created_at = ?, updated_at = ?, "
    "expires_at = NULL, created_by = ?, metadata = NULL, access_count = 0, last_accessed_at = NULL, is_active = 1 "
    "WHERE id = ?"
)


@dataclass(frozen=True)
class NewSecret:
    """What one person stores, without the value; ``chat_id`` is the workflow, ``None`` for all workflows."""

    name: str
    scope: str
    chat_id: str | None
    secret_type: str
    owner_id: str
    description: str | None = None


def _why_unusable(created_by: str | None, is_active: int, unexpired: int | None) -> str | None:
    """Why nobody can use the row, or ``None`` when its owner still can."""
    if not is_active:
        return REASON_DELETED
    if not created_by:
        return REASON_NO_OWNER
    return None if unexpired else REASON_EXPIRED


def _rows_of_name(cursor: sqlite3.Cursor, new: NewSecret) -> List[tuple]:
    """``(id, created_by, is_active, unexpired)`` of every row with this name for this workflow."""
    return cursor.execute(_SELECT_ROWS_SQL, (new.name, new.scope, new.chat_id or "")).fetchall()


def claim_name(
    cursor: sqlite3.Cursor, new: NewSecret, encrypted_value: str, workflow_owner_id: str | None
) -> Dict | None:
    """Refuse a second secret, replace an unusable row, or return ``None``: the store may insert.

    A replacement is allowed to the person the row records, and to *workflow_owner_id*, the owner the stored workflow
    records (``None`` is nobody). A row its owner can still use is never touched. The caller holds the write lock and
    commits, so of two requests at once the second one sees the first one's row.
    """
    rows = _rows_of_name(cursor, new)
    if any(new.owner_id and row[1] == new.owner_id and _why_unusable(*row[1:]) is None for row in rows):
        raise ValueError("The caller already has a secret of this name")
    if not new.chat_id or not rows:  # only a row tied to one workflow can hold the name, and there is one at most
        return None
    secret_id, stored_by, *_ = rows[0]
    reason = _why_unusable(*rows[0][1:])
    if reason is None or not new.owner_id or new.owner_id not in (stored_by, workflow_owner_id):
        return None
    return _replace(cursor, secret_id, new, encrypted_value, reason)


def _replace(cursor: sqlite3.Cursor, secret_id: str, new: NewSecret, encrypted_value: str, reason: str) -> Dict:
    """Write *new* into the row and its audit entry, and return the metadata; the caller commits."""
    now = now_utc().isoformat()
    cursor.execute(
        _REPLACE_ROW_SQL,
        (new.description, new.secret_type, encrypted_value, now, now, new.owner_id, secret_id),
    )
    record_action(cursor, secret_id, ACTION_REPLACED, new.owner_id, {"reason": reason})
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
