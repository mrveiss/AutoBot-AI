# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One scan for "which users hold an email that is not its normalised form", for either user table (#18395).

The main app and the SLM each keep their own ``users`` table. Both are read the same way, so the scan
lives here once and takes the table's model. It is read only; callers report ids and counts, never an email.
The scan keeps each fixable row's raw and normalised email in memory only, for the guarded write.

Two rows that normalise to the same value cannot both be rewritten (``email`` is unique): they are
collisions and are never listed as rewritable.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.user_management.email_normalization import normalize_email

#: The approval ``context["action"]`` and the SLM audit action of the rewrite: one name for the proposal, the
#: backend's executor, the approval read below and the SLM's own check (#17038).
REWRITE_ACTION = "user_email_normalize_rewrite"
#: The most ids one SLM rewrite request may carry. ONE definition: the SLM's request model enforces it and the
#: backend never proposes more SLM ids than it, since one approval is spent by one POST (#17038, #18395).
REWRITE_MAX_IDS = env_int_clamped("AUTOBOT_USER_EMAIL_REWRITE_MAX_IDS", 500, min_v=1)
#: The backend path (internal key only) the SLM reads an approval's status, action and ``slm_ids`` from.
APPROVAL_PATH_TEMPLATE = "/api/internal/slm/legacy-email-approvals/{approval_id}"
#: The backend path the SLM POSTs to spend that approval, atomically and once (#18395).
APPROVAL_CLAIM_PATH_TEMPLATE = APPROVAL_PATH_TEMPLATE + "/claim"


@dataclass
class EmailScan:
    """What one pass found. ``fixable`` maps a user id to the normalised email its row would be given."""

    fixable: dict[uuid.UUID, str] = field(default_factory=dict)
    #: A fixable id -> the raw email the scan read, so a write can refuse a row changed since (compare-and-set).
    originals: dict[uuid.UUID, str] = field(default_factory=dict)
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
        scan.originals[row_id] = email
    first = seen.setdefault(normal, row_id)
    if first != row_id:
        scan.collisions.update((first, row_id))
        scan.groups[first] = scan.groups[row_id] = scan._roots.setdefault(first, len(scan._roots))


def guarded_rewrite(user_model: Any, user_id: uuid.UUID, scan: EmailScan) -> Any:
    """The UPDATE that sets one fixable row's email, only while it still holds the email the scan read.

    A profile change committed after the scan makes the predicate match nothing, so the newer email is never
    restored to an older one (READ COMMITTED). The caller counts ``rowcount`` for what was written.
    """
    where = (user_model.id == user_id, user_model.email == scan.originals.get(user_id))
    return update(user_model).where(*where).values(email=scan.fixable[user_id])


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


__all__ = ["EmailScan", "guarded_rewrite", "scan_users"]
