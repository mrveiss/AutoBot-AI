# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Executes an APPROVED proposal to remove the code graph a deleted source left behind (#23514, #17038).

Deleting a code source removes its code-graph records in the same request. When that removal fails the source is
already gone, so the orphaned graph is proposed for removal (``services/source_code_graph_cleanup_proposals.py``)
instead of being dropped from the log::

    {"action": "source_code_graph_cleanup", "source_id": "...", "source_name": "..."}

Approving it runs :func:`execute_source_code_graph_cleanup` through ``services.approval_execution``. The records to
remove are computed again from ``source_id`` at execution (``graph_where``), so an approval removes exactly that
source's records and nothing else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from services.approval_execution import register_post_approval_action
from services.audit.taxonomy import AuditAction
from services.kb_cleanup_proposals import record_cleanup_outcome, require_context

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "source_code_graph_cleanup"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "services.source_code_graph_cleanup_proposals"


async def _delete_graph(source_id: str) -> int:
    """Delete the source's records; imported on use, the analytics package init is heavy (#17254)."""
    from api.codebase_analytics.index_fence import fenced_write  # noqa: PLC0415
    from api.codebase_analytics.storage import require_code_graph_collection  # noqa: PLC0415
    from services.knowledge.code_graph_prune import delete_source_graph  # noqa: PLC0415

    return await delete_source_graph(await require_code_graph_collection(), source_id, write=fenced_write)


class SourceStillRegistered(RuntimeError):
    """The proposal names a source that still exists: its graph is live, not orphaned."""


async def _source_exists(source_id: str) -> bool:
    from api.codebase_analytics.source_storage import get_source  # noqa: PLC0415

    return await get_source(source_id) is not None


async def execute_source_code_graph_cleanup(approval: "Approval", session: "AsyncSession") -> None:
    """Remove the graph an approved gate named, record what happened, and raise when it did not happen."""
    (source_id,) = require_context(approval, "source_id")
    removed, reason = 0, None
    try:
        if await _source_exists(source_id):  # fail closed: a lookup error raises into the outcome below
            raise SourceStillRegistered(source_id)
        removed = await _delete_graph(source_id)
    except Exception as exc:
        logger.error("Approved code-graph cleanup of source %s failed: %s", source_id, exc)
        reason = f"the delete did not complete ({type(exc).__name__})"
        removed = getattr(exc, "removed", 0)  # PartialGraphDelete: some records are already gone
    await record_cleanup_outcome(
        approval,
        session,
        operation=AuditAction.CODE_SOURCE_GRAPH_CLEANUP.value,
        done=reason is None,
        resource=f"code_graph:{source_id}",
        summary=f"Code-graph cleanup of a deleted source ({removed} record(s))",
        reason=reason,
        partial=bool(reason and removed),
    )
    if reason:
        raise RuntimeError(reason)


def register_source_code_graph_cleanup_action() -> None:
    """Idempotent. Server-only and admin-decided: this approves deleting stored graph records."""
    register_post_approval_action(
        ACTION, execute_source_code_graph_cleanup, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = ["ACTION", "PROPOSED_BY", "execute_source_code_graph_cleanup", "register_source_code_graph_cleanup_action"]
