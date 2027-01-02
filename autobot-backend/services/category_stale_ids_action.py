# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Executes an APPROVED proposal to drop stale ids from one category's index keys (#22223, #17038).

The proposal (``services/category_stale_ids_proposals.py``) is an ordinary approval gate::

    {"action": "category_stale_ids_drop", "category_id": "...", "fact_ids": ["...", ...]}

Approving it runs :func:`execute_category_stale_ids_drop` through ``services.approval_execution``. The ids are
checked again at that moment against both the Redis hash and the durable store (``knowledge/category_stale_ids.py``):
one that came back is kept. Only ``category:facts:{id}`` and ``category:quarantined:{id}`` lose entries; no fact
data is touched. An attempt row is written BEFORE the removal and an outcome row after it
(``services/audit/outcome.py``); the outcome also lands as a comment on the approval.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from services.approval_execution import note_not_done, register_post_approval_action

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "category_stale_ids_drop"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "services.category_stale_ids_proposals"


def _context(approval: "Approval") -> tuple[str, list[str]]:
    context = approval.context or {}
    category_id, fact_ids = context.get("category_id"), context.get("fact_ids")
    if not category_id or not fact_ids:
        # #17141: raise, so the dispatcher records the failure durably.
        raise ValueError(f"approval {approval.id} is missing category_id/fact_ids in its action context")
    return str(category_id), [str(f) for f in fact_ids]


def _event(approval: "Approval", category_id: str, fact_ids: list[str]):
    from services.audit.taxonomy import AuditAction, AuditCategory, AuditEvent

    return AuditEvent(
        category=AuditCategory.KNOWLEDGE,
        action=AuditAction.KNOWLEDGE_CATEGORY_STALE_IDS_DROP,  # the attempt and outcome rows
        actor_id=str(approval.decided_by_user or "system"),
        resource_type="knowledge_category",
        resource_id=category_id,
        metadata={"approval_id": str(approval.id), "category_id": category_id, "fact_ids": fact_ids},
    )


async def execute_category_stale_ids_drop(approval: "Approval", session: "AsyncSession") -> None:
    """Drop the ids an approved gate named from the category's index keys, and record what happened."""
    from knowledge.category_stale_ids import drop_stale_ids
    from knowledge_factory import get_knowledge_base_async
    from services.audit.outcome import FAILED, SUCCESS, record_audit_attempt, record_audit_outcome

    category_id, fact_ids = _context(approval)
    event = await record_audit_attempt(_event(approval, category_id, fact_ids))  # 503 here: nothing removed
    try:
        kb = await get_knowledge_base_async()
        if kb is None:
            raise RuntimeError("knowledge base unavailable")
        removed, kept = await drop_stale_ids(kb.redis(), category_id, fact_ids)
    except Exception as exc:
        await record_audit_outcome(event, FAILED, type(exc).__name__)
        raise
    await record_audit_outcome(_with_result(event, removed, kept), SUCCESS, attempt_id=event.id)
    # After the outcome: a failing comment write raises (the dispatcher records it) but the outcome is already linked.
    if kept:
        note_not_done(approval)
    await _comment(session, approval, category_id, len(removed), len(kept))


async def _comment(session: "AsyncSession", approval: "Approval", category_id: str, removed: int, kept: int) -> None:
    from models.approval import ApprovalComment

    body = f"Category {category_id}: dropped {removed} stale id(s) from its index keys; kept {kept}"
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


def _with_result(event, removed: list[str], kept: list[str]):
    """The attempt's event carrying which ids were removed and which kept."""
    from dataclasses import replace

    return replace(event, metadata={**event.metadata, "removed": removed, "kept": kept})


def register_category_stale_ids_action() -> None:
    """Idempotent. Server-only: the ids are the proposer's to name, never a caller's."""
    register_post_approval_action(
        ACTION, execute_category_stale_ids_drop, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = ["ACTION", "PROPOSED_BY", "execute_category_stale_ids_drop", "register_category_stale_ids_action"]
