# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes removing the code graph a deleted source left behind when its own removal failed (#23514, #17038).

A proposal only asks. It deletes nothing, cannot approve itself, and never expires into approval. A source with
a pending, rejected or revision-requested proposal is not proposed again: a denial is a person's decision.
"""

from __future__ import annotations

from sqlalchemy import select

from autobot_shared.logging_manager import get_logger
from models.approval import ApprovalStatus
from services.source_code_graph_cleanup_action import ACTION, register_source_code_graph_cleanup_action

logger = get_logger(__name__)

REQUESTED_BY = "source-code-graph-cleanup"

# Registered at import: the handler must be in place before any approve() can reach a proposal this module raised.
register_source_code_graph_cleanup_action()

#: Proposal states that keep a source from being proposed again.
_BLOCKING = (ApprovalStatus.PENDING.value, ApprovalStatus.REJECTED.value, ApprovalStatus.REVISION_REQUESTED.value)


async def _already_proposed(db, source_id: str) -> bool:
    """Whether this source has a proposal that must not be repeated. Plain columns only, any SQL dialect."""
    from models.approval import Approval, ApprovalType

    query = select(Approval.context).where(
        Approval.approval_type == ApprovalType.DESTRUCTIVE_ACTION.value,
        Approval.requested_by_agent == REQUESTED_BY,
        Approval.status.in_(_BLOCKING),
    )
    contexts = (await db.execute(query)).scalars().all()
    return any(c and c.get("action") == ACTION and c.get("source_id") == source_id for c in contexts)


async def propose_graph_removal(source_id: str, source_name: str) -> str | None:
    """File the proposal for ``source_id``'s orphaned graph; the approval id, or ``None`` when one already stands."""
    from models.approval import ApprovalType
    from services.approval_gate_service import ApprovalGateService
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as db:
        if await _already_proposed(db, source_id):
            return None
        approval = await ApprovalGateService(db).create_approval(
            title=f"Remove code graph of deleted code source: {source_name or source_id}"[:200],
            approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
            description="The code source was deleted but removing its code-graph records failed; they remain.",
            requested_by_agent=REQUESTED_BY,
            context={"action": ACTION, "source_id": source_id, "source_name": source_name},
        )
    return str(approval.id)


async def propose_graph_removal_logged(source_id: str, source_name: str) -> None:
    """For the source-delete path, which must not fail on it: a failure is logged at error, the graph stays."""
    try:
        if await propose_graph_removal(source_id, source_name):
            logger.info("Raised a code-graph cleanup proposal for deleted source %s", source_id)
    except Exception as exc:
        logger.error("Could not raise a code-graph cleanup proposal for source %s (graph kept): %s", source_id, exc)
