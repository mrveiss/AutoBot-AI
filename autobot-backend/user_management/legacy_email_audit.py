# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Find users whose stored email is not its normalised form, and PROPOSE the rewrite (#18395, #17038).

Every write stores ``normalize_email(email)`` and every lookup compares the normalised input with
``lower(User.email)``, so a legacy row kept in a compatibility form (fullwidth characters, ``ß``, stray
whitespace) never matches. Closing that gap rewrites stored data, so an agent only proposes it: this
module reads users in bounded id-ordered batches, writes no user row, and raises ONE pending approval
naming a count, a capped list of user ids and a digest. Emails are personal data and appear nowhere in
the proposal, a log line or a return value; ids only.

Two rows that normalise to the same value cannot both be rewritten (``email`` is unique). They are
reported separately as collisions and are never listed as rewritable. A human approves; the rewrite is
``user_management.legacy_email_rewrite_action``.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import select, text

from autobot_shared.env_utils import env_int_clamped, env_str
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.email_normalization import normalize_email
from models.approval import Approval, ApprovalType
from services.kb_approved_delete import pending_approval
from user_management.models.user import User

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

#: The ``context["action"]`` the proposal names, so the registry routes its approval to the rewrite.
ACTION = "user_email_normalize_rewrite"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "user_management.legacy_email_audit"
REQUESTER = "user-email-audit"
USER_EMAIL_AUDIT_SCHEDULE = env_str("AUTOBOT_USER_EMAIL_AUDIT_SCHEDULE", "40 3 * * 0")
BATCH_SIZE = env_int_clamped("AUTOBOT_USER_EMAIL_AUDIT_BATCH_SIZE", 500, min_v=50)
LISTED_MAX = env_int_clamped("AUTOBOT_USER_EMAIL_AUDIT_LISTED_MAX", 200, min_v=1)


@dataclass
class EmailScan:
    """What one pass found. ``fixable`` maps a user id to the normalised email its row would be given."""

    fixable: dict[uuid.UUID, str] = field(default_factory=dict)
    collisions: set[uuid.UUID] = field(default_factory=set)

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


async def scan_legacy_emails(session: "AsyncSession") -> EmailScan:
    """Read every user in id order, ``BATCH_SIZE`` at a time; read only."""
    scan, seen = EmailScan(), {}
    last: uuid.UUID | None = None
    while True:
        query = select(User.id, User.email).order_by(User.id).limit(BATCH_SIZE)
        if last is not None:
            query = query.where(User.id > last)
        rows = (await session.execute(query)).all()
        for row_id, email in rows:
            _note_row(scan, seen, row_id, email)
        if len(rows) < BATCH_SIZE:
            return scan
        last = rows[-1][0]


def digest_of(rewritable: list[uuid.UUID], collisions: set[uuid.UUID]) -> str:
    """A stable digest of the two id sets: it changes when either set does."""
    parts = [str(i) for i in sorted(rewritable)] + ["|"] + [str(i) for i in sorted(collisions)]
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _context(scan: EmailScan, rewritable: list[uuid.UUID]) -> dict:
    listed = rewritable[:LISTED_MAX]
    collided = sorted(scan.collisions)
    return {
        "action": ACTION,
        "requested_by": REQUESTER,
        "count": len(rewritable),
        "user_ids": [str(i) for i in listed],
        "user_ids_truncated": len(listed) < len(rewritable),
        "collision_count": len(collided),
        "collision_user_ids": [str(i) for i in collided[:LISTED_MAX]],
        "digest": digest_of(rewritable, scan.collisions),
    }


async def _raise_proposal(session: "AsyncSession", context: dict) -> Approval:
    from services.approval_gate_service import ApprovalGateService  # noqa: PLC0415 -- it imports the registry

    return await ApprovalGateService(session).create_approval(
        title="Rewrite user emails to their normalised form",
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        description=(
            f"{context['count']} user email(s) are stored in a form that differs from their normalised form "
            f"and match no lookup. Approving rewrites only the email column of the listed users, and only "
            f"those that still differ and collide with no other user. {context['collision_count']} "
            "colliding user(s) are reported and never rewritten."
        ),
        requested_by_agent=REQUESTER,
        context=context,
    )


async def propose_legacy_email_rewrite(session: "AsyncSession") -> dict[str, int]:
    """Raise at most one pending proposal for the legacy emails; rewrite nothing.

    An advisory lock held to the end of the transaction serialises proposers. While a proposal is
    pending nothing is scanned. Returns counts only, so a run is legible and no email is exposed.
    """
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:name))"), {"name": ACTION})
    if await pending_approval(session, ACTION) is not None:
        return {"rewritable": 0, "collisions": 0, "proposed": 0, "pending": 1}
    scan = await scan_legacy_emails(session)
    rewritable = scan.rewritable()
    counts = {"rewritable": len(rewritable), "collisions": len(scan.collisions), "proposed": 0, "pending": 0}
    logger.info("#18395: %(rewritable)d legacy email(s), %(collisions)d collision(s)", counts)
    if rewritable:
        await _raise_proposal(session, _context(scan, rewritable))
        counts["proposed"] = 1
    return counts


__all__ = ["ACTION", "PROPOSED_BY", "propose_legacy_email_rewrite", "scan_legacy_emails"]
