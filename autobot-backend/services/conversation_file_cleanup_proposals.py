# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Turns due ``file_cleanup_queue`` entries into approval-gate proposals (#20234, #17038).

A proposal only asks. It deletes nothing, cannot approve itself, and never expires into
approval; a proposal nobody reviews stays pending in the Approvals inbox. A file with a
pending, rejected or revision-requested proposal is not proposed again: a denial is a person's
decision and stays one. An approved proposal whose removal failed, an expired one and a
withdrawn one leave the queue row unprocessed (the queue, not the proposal, records that the
bytes are gone), so the next sweep proposes that file again, until the removal has been refused
``AUTOBOT_CONVERSATION_FILE_CLEANUP_MAX_ATTEMPTS`` times (``conversation_file_cleanup.py``).

Two workers can both read "not proposed yet"; the partial unique index
``uq_approvals_pending_file_cleanup`` (migration 20261101_110) lets exactly one insert win, and the
loser's ``IntegrityError`` is read as "already proposed".
"""

from __future__ import annotations

from autobot_shared.logging_manager import get_logger
from services.conversation_file_cleanup_action import ACTION, register_conversation_file_cleanup_action
from services.kb_cleanup_proposals import create_proposal_or_none, propose_logged, proposed_values

logger = get_logger(__name__)

REQUESTED_BY = "conversation-file-cleanup"

# Registered at import, like api/legacy_transcript_disposal.py: the handler must be in
# place before any approve() can reach a proposal this module raised.
register_conversation_file_cleanup_action()


async def _propose_one(db, service, item: dict):
    """Create the proposal, or ``None`` when another worker's pending one won the unique index."""
    return await create_proposal_or_none(
        db,
        service,
        requested_by=REQUESTED_BY,
        title=f"Remove deleted conversation file: {item['original_filename']}",
        description=f"The file was deleted from its conversation; its {item['file_size']} bytes are still on disk.",
        context={"action": ACTION, "file_id": item["file_id"], "session_id": item["session_id"]},
    )


async def propose_cleanups_for(db, candidates: list[dict]) -> list[str]:
    """Create one PENDING proposal per candidate with no pending or denied proposal; returns the new ids."""
    from services.approval_gate_service import ApprovalGateService

    seen = await proposed_values(db, REQUESTED_BY, ACTION, "file_id")
    service = ApprovalGateService(db)
    created = []
    for item in candidates:
        if item["file_id"] in seen:
            continue
        approval = await _propose_one(db, service, item)
        if approval is not None:
            created.append(str(approval.id))
    return created


async def propose_due_cleanups(manager) -> list[str]:
    """Sweep the queue and raise proposals. Never removes anything."""
    from conversation_file_cleanup import list_cleanup_candidates
    from user_management.database import get_async_session_factory

    candidates = await list_cleanup_candidates(manager)
    if not candidates:
        return []
    async with get_async_session_factory()() as db:
        return await propose_cleanups_for(db, candidates)


async def propose_due_cleanups_logged(manager) -> None:
    """Trigger for callers that must not fail on it: a failure is logged at error, the files stay."""
    created = await propose_logged(propose_due_cleanups(manager), "conversation file cleanup proposals", "files")
    if created:
        logger.info("Raised %d conversation file cleanup proposal(s) for review", len(created))
