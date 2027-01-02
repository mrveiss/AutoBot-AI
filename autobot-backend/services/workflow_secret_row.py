# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may store a workflow secret under a name, decided in the store's own write transaction (#22656).

One person has one unexpired secret per name and workflow. The secrets table holds one row per name and workflow, and
a deleted or expired row counts too. Such a row is set aside inside the store request of a person who may: its name
changes, every other column stays, and the audit entry keeps the name it had, so it can be put back. An unexpired
active row is never changed here.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Dict, List

from services.secrets_audit_store import REASON_EXPIRED, record_action

#: The audit action of a row set aside; its details hold why it made room and the name it had.
ACTION_SET_ASIDE = "set_aside"
REASON_DELETED = "deleted"
#: The name of a row set aside starts with this. No API accepts a name with a colon, and the row id keeps it unique.
SET_ASIDE_PREFIX = "set-aside:"

# The same "unexpired" rule as the store's own list query. No workflow is NULL or empty: the secret for all of them.
_SELECT_ROWS_SQL = (
    "SELECT id, created_by, is_active, (expires_at IS NULL OR datetime(expires_at) > datetime('now')) "
    "FROM secrets WHERE name = ? AND scope = ? AND COALESCE(chat_id, '') = ?"
)
_SET_ASIDE_SQL = "UPDATE secrets SET name = ? WHERE id = ?"
# Metadata only, for the administrator's view: inactive and expired rows too, and never the value column.
_METADATA_SQL = (
    "SELECT id, name, chat_id AS workflow_id, created_by AS owner_id, is_active AS active, "
    "NOT COALESCE(expires_at IS NULL OR datetime(expires_at) > datetime('now'), 0) AS expired, "
    "created_at, updated_at, expires_at FROM secrets WHERE scope = ?"
)


class SecretNameHeld(ValueError):
    """A stored entry holds the name for this workflow, and this store may not set it aside."""

    public_detail = (
        "This name is already held for this workflow. "
        "Store the secret without a workflow_id, or ask an administrator."
    )

    def __init__(self) -> None:
        super().__init__(self.public_detail)


@dataclass(frozen=True)
class NewSecret:
    """Who stores which name; ``chat_id`` is the workflow, ``None`` for all workflows."""

    name: str
    scope: str
    chat_id: str | None
    owner_id: str


def _why_unusable(is_active: int, unexpired: int | None) -> str | None:
    """Why the row may make room, or ``None`` while it is active and unexpired."""
    if not is_active:
        return REASON_DELETED
    return None if unexpired else REASON_EXPIRED


def _rows_of_name(cursor: sqlite3.Cursor, new: NewSecret) -> List[tuple]:
    """``(id, created_by, is_active, unexpired)`` of every row with this name for this workflow."""
    return cursor.execute(_SELECT_ROWS_SQL, (new.name, new.scope, new.chat_id or "")).fetchall()


def claim_name(cursor: sqlite3.Cursor, new: NewSecret, workflow_owner_id: str | None) -> Dict[str, str] | None:
    """Refuse a held name, or make room for the store's insert by setting a deleted or expired row aside.

    That is allowed to the person the row records, and to *workflow_owner_id*, the owner the stored workflow records
    (``None`` is nobody). The caller holds the write lock and commits, so of two requests at once the second one sees
    the first one's row. Returns ``set_aside_id``, the id of the row set aside, or ``None``.
    """
    rows = _rows_of_name(cursor, new)
    if any(new.owner_id and row[1] == new.owner_id and _why_unusable(*row[2:]) is None for row in rows):
        raise ValueError("The caller already has a secret of this name")
    if not new.chat_id or not rows:  # only a row tied to one workflow can hold the name, and there is one at most
        return None
    secret_id, stored_by, *state = rows[0]
    reason = _why_unusable(*state)
    if reason is None or not new.owner_id or new.owner_id not in (stored_by, workflow_owner_id):
        raise SecretNameHeld()
    _set_aside(cursor, secret_id, new, reason)
    return {"set_aside_id": secret_id}


def _set_aside(cursor: sqlite3.Cursor, secret_id: str, new: NewSecret, reason: str) -> None:
    """Free the name: only the ``name`` column of the old row changes; the caller commits."""
    cursor.execute(_SET_ASIDE_SQL, (f"{SET_ASIDE_PREFIX}{secret_id}", secret_id))
    record_action(cursor, secret_id, ACTION_SET_ASIDE, new.owner_id, {"reason": reason, "name": new.name})


def stored_secret_metadata(db_path: str, scope: str, secret_id: str | None = None) -> List[Dict]:
    """Every stored row of *scope*, newest first, or the one with *secret_id*."""
    query, params = _METADATA_SQL, (scope,)
    if secret_id is not None:
        query, params = f"{query} AND id = ?", (scope, secret_id)
    conn = sqlite3.connect(db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
    try:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(f"{query} ORDER BY created_at DESC", params).fetchall()]
    finally:
        conn.close()
