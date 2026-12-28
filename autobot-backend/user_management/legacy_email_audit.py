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
from typing import TYPE_CHECKING

from sqlalchemy import text

from autobot_shared.env_utils import env_int_clamped, env_str
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.legacy_email_scan import REWRITE_ACTION, REWRITE_MAX_IDS, EmailScan, scan_users
from models.approval import Approval, ApprovalType
from services.kb_approved_delete import pending_approval
from user_management.models.user import User
from user_management.slm_legacy_emails import fetch_slm_scan

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

#: The ``context["action"]`` the proposal names, so the registry routes its approval to the rewrite.
ACTION = REWRITE_ACTION
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "user_management.legacy_email_audit"
REQUESTER = "user-email-audit"
USER_EMAIL_AUDIT_SCHEDULE = env_str("AUTOBOT_USER_EMAIL_AUDIT_SCHEDULE", "40 3 * * 0")
BATCH_SIZE = env_int_clamped("AUTOBOT_USER_EMAIL_AUDIT_BATCH_SIZE", 500, min_v=50)
LISTED_MAX = env_int_clamped("AUTOBOT_USER_EMAIL_AUDIT_LISTED_MAX", 200, min_v=1)


async def scan_legacy_emails(session: "AsyncSession") -> EmailScan:
    """Read every backend user in id order, ``BATCH_SIZE`` at a time; read only."""
    return await scan_users(session, User, BATCH_SIZE)


def digest_of(
    rewritable: list[uuid.UUID],
    collisions: set[uuid.UUID],
    slm_rewritable: list[uuid.UUID] = (),
    slm_collisions: set[uuid.UUID] = frozenset(),
) -> str:
    """A stable digest of the id sets: it changes when any of them does. SLM ids sit behind their own marker."""
    parts = [str(i) for i in sorted(rewritable)] + ["|"] + [str(i) for i in sorted(collisions)]
    if slm_rewritable or slm_collisions:
        parts += ["slm", *map(str, sorted(slm_rewritable)), "|", *map(str, sorted(slm_collisions))]
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _context(scan: EmailScan, rewritable: list[uuid.UUID], slm: EmailScan | None = None) -> dict:
    slm = slm or EmailScan()
    slm_rewritable = slm.rewritable()
    collided = sorted(scan.collisions)
    slm_max = min(LISTED_MAX, REWRITE_MAX_IDS)  # the SLM refuses a request over its limit, and one approval is one POST
    return {
        "action": ACTION,
        "requested_by": REQUESTER,
        "count": len(rewritable) + len(slm_rewritable),
        "user_ids": [str(i) for i in rewritable[:LISTED_MAX]],
        "user_ids_truncated": len(rewritable) > LISTED_MAX,
        "collision_count": len(collided) + len(slm.collisions),
        "collision_user_ids": [str(i) for i in collided[:LISTED_MAX]],
        "slm_ids": [str(i) for i in slm_rewritable[:slm_max]],
        "slm_ids_truncated": len(slm_rewritable) > slm_max,
        "slm_collision_ids": [str(i) for i in sorted(slm.collisions)[:LISTED_MAX]],
        "digest": digest_of(rewritable, scan.collisions, slm_rewritable, slm.collisions),
    }


async def _raise_proposal(session: "AsyncSession", context: dict) -> Approval:
    from services.approval_gate_service import ApprovalGateService  # noqa: PLC0415 -- it imports the registry

    return await ApprovalGateService(session).create_approval(
        title="Rewrite user emails to their normalised form",
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        description=(
            f"{context['count']} user email(s) are stored in a form that differs from their normalised form "
            f"and match no lookup ({len(context['slm_ids'])} listed are SLM users). Approving rewrites only the "
            f"email column of the listed users, and only those that still differ and collide with no other user. "
            f"{context['collision_count']} colliding user(s) are reported and never rewritten."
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
        return {"rewritable": 0, "collisions": 0, "slm_rewritable": 0, "slm_collisions": 0, "proposed": 0, "pending": 1}
    scan = await scan_legacy_emails(session)
    slm = await fetch_slm_scan()  # None when the SLM cannot be read: logged, and the backend users go ahead alone
    rewritable, slm_rewritable = scan.rewritable(), slm.rewritable() if slm else []
    counts = {
        "rewritable": len(rewritable),
        "collisions": len(scan.collisions),
        "slm_rewritable": len(slm_rewritable),
        "slm_collisions": len(slm.collisions) if slm else 0,
        "proposed": 0,
        "pending": 0,
    }
    logger.info("#18395: legacy emails found: %s", counts)
    if rewritable or slm_rewritable:
        await _raise_proposal(session, _context(scan, rewritable, slm))
        counts["proposed"] = 1
    return counts


__all__ = ["ACTION", "EmailScan", "PROPOSED_BY", "propose_legacy_email_rewrite", "scan_legacy_emails"]
