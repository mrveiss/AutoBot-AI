# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes removing the code graph a deleted source left behind when its own removal failed (#23514, #17038).

A proposal only asks. It deletes nothing, cannot approve itself, and never expires into approval. A source with
a pending, rejected or revision-requested proposal is not proposed again: a denial is a person's decision.
"""

from __future__ import annotations

from autobot_shared.logging_manager import get_logger
from services.kb_cleanup_proposals import create_proposal_or_none, propose_logged, proposed_values
from services.source_code_graph_cleanup_action import ACTION, register_source_code_graph_cleanup_action

logger = get_logger(__name__)

REQUESTED_BY = "source-code-graph-cleanup"
TITLE_PREFIX = "Remove code graph of deleted code source: "

# Registered at import: the handler must be in place before any approve() can reach a proposal this module raised.
register_source_code_graph_cleanup_action()


async def propose_graph_removal(source_id: str, source_name: str) -> str | None:
    """File the proposal for ``source_id``'s orphaned graph; the approval id, or ``None`` when one already stands."""
    from services.approval_gate_service import ApprovalGateService
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as db:
        if source_id in await proposed_values(db, REQUESTED_BY, ACTION, "source_id"):
            return None
        approval = await create_proposal_or_none(
            db,
            ApprovalGateService(db),
            requested_by=REQUESTED_BY,
            title=f"{TITLE_PREFIX}{source_name or source_id}",
            description="The code source was deleted but removing its code-graph records failed; they remain.",
            context={"action": ACTION, "source_id": source_id, "source_name": source_name},
        )
    return str(approval.id) if approval else None


async def propose_graph_removal_logged(source_id: str, source_name: str) -> None:
    """For the source-delete path, which must not fail on it: a failure is logged at error, the graph stays."""
    what = f"a code-graph cleanup proposal for source {source_id}"
    if await propose_logged(propose_graph_removal(source_id, source_name), what, "graph"):
        logger.info("Raised a code-graph cleanup proposal for deleted source %s", source_id)
