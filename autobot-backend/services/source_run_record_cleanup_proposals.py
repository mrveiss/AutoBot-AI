# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes removing a deleted code source's run record; a human decides (#21417, #17038).

A proposal only asks. It deletes nothing, cannot approve itself, and never expires into approval: one
nobody reviews stays pending in the Approvals inbox. It names the source and the record
(``services/source_run_record_cleanup_action.py`` removes exactly that record once it is approved).
A source with a pending, rejected or revision-requested proposal is not proposed again -- a denial is a
person's decision and stays one.
"""

from __future__ import annotations

from autobot_shared.logging_manager import get_logger
from services.kb_cleanup_proposals import create_proposal_or_none, propose_logged, proposed_values
from services.source_run_record_cleanup_action import ACTION, register_source_run_record_cleanup_action

logger = get_logger(__name__)

REQUESTED_BY = "source-run-record-cleanup"
TITLE_PREFIX = "Remove run record of deleted code source: "

# Registered at import: the handler must be in place before any approve() can reach a proposal
# this module raised (as services/conversation_file_cleanup_proposals.py does).
register_source_run_record_cleanup_action()


async def propose_run_record_removal(source_id: str, source_name: str) -> str | None:
    """File the proposal for ``source_id``'s run record; returns the approval id, or ``None`` if none is needed.

    None is returned when the source has no run record, or already has a proposal that stands.
    """
    from api.codebase_analytics.run_status import describe_run_state, run_record_id
    from services.approval_gate_service import ApprovalGateService
    from user_management.database import get_async_session_factory

    record_id = run_record_id(source_id)
    try:
        run = await describe_run_state(source_id, strict=True)
    except RuntimeError:
        # The store could not be opened: "no record" cannot be told from "unknown", so say the record is kept.
        logger.error(
            "Code collection unavailable: no cleanup proposed for %s of deleted source %s", record_id, source_id
        )
        return None
    if run is None:
        return None
    async with get_async_session_factory()() as db:
        if source_id in await proposed_values(db, REQUESTED_BY, ACTION, "source_id"):
            return None
        approval = await create_proposal_or_none(
            db,
            ApprovalGateService(db),
            requested_by=REQUESTED_BY,
            title=f"{TITLE_PREFIX}{source_name}",
            description=f"The code source was deleted; its run record {record_id} (status, timestamps) remains.",
            context={"action": ACTION, "source_id": source_id, "source_name": source_name, "record_id": record_id},
        )
    return str(approval.id) if approval else None


async def propose_run_record_removal_logged(source_id: str, source_name: str) -> None:
    """For the source-delete path, which must not fail on it: a failure is logged at error, the record stays."""
    what = f"a run record cleanup proposal for source {source_id}"
    proposed = await propose_logged(propose_run_record_removal(source_id, source_name), what, "record")
    if proposed:
        logger.info("Raised a run record cleanup proposal for deleted source %s", source_id)
