# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One scan for "which users hold an email that is not its normalised form", for either user table (#18395).

The main app and the SLM each keep their own ``users`` table. Both are read the same way, so the scan
lives here once and takes the table's model. It is read only and holds no email beyond the row being
folded in; callers report ids and counts, never an email.

Two rows that normalise to the same value cannot both be rewritten (``email`` is unique): they are
collisions and are never listed as rewritable.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.user_management.email_normalization import normalize_email

#: The approval ``context["action"]`` and the SLM audit action of the rewrite: one name for the proposal, the
#: backend's executor, the approval read below and the SLM's own check (#17038).
REWRITE_ACTION = "user_email_normalize_rewrite"
#: The backend path (internal key only) the SLM reads an approval's status, action and ``slm_ids`` from.
APPROVAL_PATH_TEMPLATE = "/api/internal/slm/legacy-email-approvals/{approval_id}"
#: The backend path the SLM POSTs to spend that approval, atomically and once (#18395).
APPROVAL_CLAIM_PATH_TEMPLATE = APPROVAL_PATH_TEMPLATE + "/claim"


@dataclass
class EmailScan:
    """What one pass found. ``fixable`` maps a user id to the normalised email its row would be given."""

    fixable: dict[uuid.UUID, str] = field(default_factory=dict)
    collisions: set[uuid.UUID] = field(default_factory=set)
    #: Collision id -> the ordinal of its group (rows that normalise alike share one); never a hash of an email.
    groups: dict[uuid.UUID, int] = field(default_factory=dict)
    _roots: dict[uuid.UUID, int] = field(default_factory=dict, repr=False)

    def rewritable(self) -> list[uuid.UUID]:
        """Ids that differ and collide with no other row, in a stable order."""
        return sorted(i for i in self.fixable if i not in self.collisions)


def _note_row(scan: EmailScan, seen: dict[str, uuid.UUID], row_id: uuid.UUID, email: str) -> None:
    """Fold one row into *scan*; *seen* maps each normalised value to the first id that produced it."""
    normal = normalize_email(email)
    if normal != email:
        scan.fixable[row_id] = normal
    first = seen.setdefault(normal, row_id)
    if first != row_id:
        scan.collisions.update((first, row_id))
        scan.groups[first] = scan.groups[row_id] = scan._roots.setdefault(first, len(scan._roots))


async def scan_users(session: AsyncSession, user_model: Any, batch_size: int) -> EmailScan:
    """Read every row of *user_model* in id order, *batch_size* at a time; read only."""
    scan = EmailScan()
    seen: dict[str, uuid.UUID] = {}
    last: uuid.UUID | None = None
    while True:
        query = select(user_model.id, user_model.email).order_by(user_model.id).limit(batch_size)
        if last is not None:
            query = query.where(user_model.id > last)
        rows = (await session.execute(query)).all()
        for row_id, email in rows:
            _note_row(scan, seen, row_id, email)
        if len(rows) < batch_size:
            return scan
        last = rows[-1][0]


__all__ = ["EmailScan", "scan_users"]
