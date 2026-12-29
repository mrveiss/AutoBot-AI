# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's check that a legacy-email rewrite was approved by a human in the backend's queue (#18395, #17038).

The internal service key proves a service, not a human decision, so the SLM never takes ``approval_id`` on
trust. Before the first write it reads the approval from the backend (status, action, listed ids; never an
email) and refuses unless the approval is approved, names this action, lists every requested id, and has not
already driven a successful rewrite here. It then CLAIMS the approval (one atomic backend UPDATE), so concurrent
requests cannot both pass; a 409 refuses. A backend that cannot be reached refuses too: nothing is written.
A claim is never undone: a rewrite that fails afterwards is retried by the next audit's new proposal (#18395).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.legacy_email_scan import (
    APPROVAL_CLAIM_PATH_TEMPLATE,
    APPROVAL_PATH_TEMPLATE,
    REWRITE_ACTION,
)
from models.database import SlmNodeAuditLog
from services.main_backend_client import MainBackendUnavailable, backend_url, call_main_backend

logger = get_logger(__name__)

#: The backend's 409 reasons that may be carried into the 403 detail and the audit row (fixed text, never an email).
CLAIM_REFUSALS = frozenset({"approval already used", "approval is not approved", "approval names another action"})

#: The approval statuses under which the backend's executor may call the SLM.
APPROVED_STATUSES = frozenset({"approved", "executing"})


class RewriteRefused(Exception):
    """The rewrite may not proceed; ``status_code`` is what the route answers and ``reason`` is audited."""

    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


async def _read_approval(approval_id: str) -> dict:
    """The backend's answer for *approval_id*; any failure to get a clear one refuses the rewrite."""
    path = APPROVAL_PATH_TEMPLATE.format(approval_id=approval_id)
    try:
        await assert_egress_policy(f"{backend_url().rstrip('/')}{path}")  # #17576
        response = await call_main_backend("GET", path.removeprefix("/api/"), service="Legacy email rewrite")
    except (MainBackendUnavailable, EgressBlockedError) as exc:
        logger.error("legacy email rewrite refused: the backend could not verify the approval (%s)", type(exc).__name__)
        raise RewriteRefused(503, "the approval could not be verified") from exc
    if response.status_code in (403, 404):
        raise RewriteRefused(403, "no such approval")
    if response.status_code != 200:
        raise RewriteRefused(503, "the approval could not be verified")
    return response.json()


def _mismatch(data: dict, user_ids: list[uuid.UUID]) -> str | None:
    """Why the approval does not authorize *user_ids*, or ``None`` when it does."""
    listed = {str(i) for i in data.get("slm_ids") or []}
    checks = (
        (data.get("status") in APPROVED_STATUSES, "approval is not approved"),
        (data.get("action") == REWRITE_ACTION, "approval names another action"),
        ({str(i) for i in user_ids} <= listed, "ids are not all listed by the approval"),
    )
    return next((reason for ok, reason in checks if not ok), None)


async def _already_rewritten(audit_db: AsyncSession, approval_id: str) -> bool:
    """Whether a successful rewrite entry for *approval_id* is already in the audit table (replay guard).

    *audit_db* is a control-plane session: the audit table is not in the users database.
    """
    rows = await audit_db.execute(
        select(SlmNodeAuditLog.extra_data).where(
            SlmNodeAuditLog.action == REWRITE_ACTION, SlmNodeAuditLog.resource_id == approval_id
        )
    )
    found = any((extra or {}).get("result") == "success" for (extra,) in rows.all())
    await audit_db.commit()  # end the read's transaction: the backend calls that follow can take long
    return found


def _claim_refusal(response: object) -> str:
    """The backend's 409 reason when it is one of :data:`CLAIM_REFUSALS`, else ``approval already used``."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    return detail if detail in CLAIM_REFUSALS else "approval already used"


async def _claim_approval(approval_id: str) -> None:
    """Spend the approval at the backend; a 409 (already spent) or any other answer refuses the rewrite."""
    path = APPROVAL_CLAIM_PATH_TEMPLATE.format(approval_id=approval_id)
    try:
        await assert_egress_policy(f"{backend_url().rstrip('/')}{path}")  # #17576
        response = await call_main_backend("POST", path.removeprefix("/api/"), service="Legacy email rewrite")
    except (MainBackendUnavailable, EgressBlockedError) as exc:
        logger.error("legacy email rewrite refused: the backend could not claim the approval (%s)", type(exc).__name__)
        raise RewriteRefused(503, "the approval could not be claimed") from exc
    if response.status_code == 409:
        raise RewriteRefused(403, _claim_refusal(response))
    if response.status_code != 200:
        raise RewriteRefused(503, "the approval could not be claimed")


async def verify_approval(audit_db: AsyncSession, approval_id: str, user_ids: list[uuid.UUID]) -> None:
    """Raise :class:`RewriteRefused` unless a human's approved, unspent approval lists every id."""
    if await _already_rewritten(audit_db, approval_id):
        raise RewriteRefused(403, "approval already used")
    if reason := _mismatch(await _read_approval(approval_id), user_ids):
        raise RewriteRefused(403, reason)
    await _claim_approval(approval_id)
