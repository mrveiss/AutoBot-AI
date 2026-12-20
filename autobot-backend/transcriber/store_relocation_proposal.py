# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes, once at startup, copying an existing transcriber store into the data dir (#23526, #17038).

``upload_security._warn_if_legacy_store_unmoved`` only logs. This raises the ``destructive_action`` approval a
human decides on; nothing is copied here. Idempotent: a pending proposal is reused, never duplicated.
Importing the module registers the handler, so it is in place before any approval can reach it.
"""

from __future__ import annotations

from sqlalchemy import select

from autobot_shared.logging_manager import get_logger
from services.transcriber_store_relocation_action import (
    ACTION,
    pending_relocation,
    register_transcriber_store_relocation,
)

logger = get_logger(__name__)

register_transcriber_store_relocation()


async def _pending_proposal_id(db) -> str | None:
    from models.approval import Approval, ApprovalStatus

    query = select(Approval.id).where(
        Approval.status == ApprovalStatus.PENDING.value,
        Approval.context["action"].astext == ACTION,
    )
    found = (await db.execute(query)).scalars().first()
    return str(found) if found else None


async def propose_store_relocation() -> str | None:
    """Raise (or reuse the pending) proposal when an old store awaits relocation; ``None`` when none does."""
    plan = pending_relocation()
    if plan is None:
        return None
    from models.approval import ApprovalType
    from services.approval_gate_service import ApprovalGateService
    from user_management.database import get_async_session_factory

    old, new = plan
    async with get_async_session_factory()() as db:
        if existing := await _pending_proposal_id(db):
            return existing
        approval = await ApprovalGateService(db).create_approval(
            title="Copy the transcriber store into the data directory",
            approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
            description=(
                "The transcriber store default moved under the data directory (#23511). Approving COPIES the "
                "old store to the new location and rewrites the recording paths; the old store stays in place."
            ),
            context={"action": ACTION, "old": str(old), "new": str(new)},
        )
    logger.warning("Proposed relocation of the transcriber store (approval %s, #23526)", approval.id)
    return str(approval.id)
