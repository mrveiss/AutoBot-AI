# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes, and on approval runs, the removal of the old shared code collection (#24434, #17038).

Once every registered source is read from a generation of its own, nothing reads ``autobot_code``. It still holds
the entries deleted vectors left behind, so it is worth removing, but code never does that on its own: the proposal
only asks. Approving it runs :func:`execute_legacy_removal`, which checks again that no source is still read from
the collection, that it holds no more folder analyses than the approver was told, and copies any run record
that exists only there before deleting it.

Two runs finishing together can each raise a proposal (no unique index). Approving the second removes nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from knowledge.code_generations import LEGACY_COLLECTION
from services.approval_execution import register_post_approval_action
from services.audit.taxonomy import AuditAction
from services.kb_cleanup_proposals import (
    create_proposal_or_none,
    propose_logged,
    proposed_values,
    record_cleanup_outcome,
    require_context,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

ACTION = "code_index_legacy_removal"
PROPOSED_BY = "api.codebase_analytics.legacy_removal"
REQUESTED_BY = "code-index-legacy-removal"


async def propose_legacy_removal() -> str | None:
    """File the proposal when the old collection is no longer read; the approval id, else None."""
    from services.approval_gate_service import ApprovalGateService  # noqa: PLC0415
    from user_management.database import get_async_session_factory  # noqa: PLC0415

    from .collection_retirement import index_client, legacy_holdings  # noqa: PLC0415

    client = await index_client()
    if await client.get_collection_or_none(LEGACY_COLLECTION) is None:
        return None
    holdings = await legacy_holdings(client)
    if holdings.registered:
        return None
    folders = len(holdings.folders)
    async with get_async_session_factory()() as db:
        if LEGACY_COLLECTION in await proposed_values(db, REQUESTED_BY, ACTION, "collection"):
            return None
        approval = await create_proposal_or_none(
            db,
            ApprovalGateService(db),
            requested_by=REQUESTED_BY,
            title="Remove the old shared code index collection",
            description=(
                "Every registered code source is now indexed in its own collection. Removing the old shared "
                "collection frees the space its deleted entries take. Run records in it are copied first. "
                f"It also holds {folders} folder analyses without a collection of their own; they are removed too."
            ),
            context={"action": ACTION, "collection": LEGACY_COLLECTION, "folder_analyses": folders},
        )
    return str(approval.id) if approval else None


async def propose_legacy_removal_logged() -> None:
    """For the end of a run, which must not fail on it: a failure is logged at error, the collection stays."""
    await propose_logged(propose_legacy_removal(), "a removal proposal for the old code collection", "collection")


async def execute_legacy_removal(approval: "Approval", session: "AsyncSession") -> None:
    """Remove the collection an approved gate named, record what happened, and raise when it did not happen."""
    (collection,) = require_context(approval, "collection")
    removed, reason = False, None
    try:
        if collection != LEGACY_COLLECTION:
            raise ValueError("this action removes the old shared code collection only")
        from .collection_retirement import remove_legacy_collection  # noqa: PLC0415

        removed = await remove_legacy_collection(int((approval.context or {}).get("folder_analyses") or 0))
    except Exception as exc:
        logger.error("Approved removal of %s failed: %s", collection, exc)
        reason = f"the removal did not complete ({type(exc).__name__})"
    await record_cleanup_outcome(
        approval,
        session,
        operation=AuditAction.CODE_INDEX_LEGACY_REMOVAL.value,
        done=reason is None,
        resource=f"chroma_collection:{collection}",
        summary="Removal of the old shared code collection" + ("" if removed else " (nothing removed)"),
        reason=reason,
    )
    if reason:
        raise RuntimeError(reason)


def register_legacy_removal_action() -> None:
    """Idempotent. Server-only and admin-decided: this approves deleting stored data."""
    register_post_approval_action(
        ACTION, execute_legacy_removal, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


# Registered at import: the handler must be in place before any approve() can reach a proposal raised here.
register_legacy_removal_action()
