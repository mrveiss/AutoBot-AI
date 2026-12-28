# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes dropping category-index ids whose fact is gone from the durable store; a human decides (#22223, #17038).

A proposal only asks. It removes nothing, cannot approve itself, and never expires into approval: one nobody
reviews stays pending in the Approvals inbox. Its title, description and context name the category and every id
(the paper trail); ``services/category_stale_ids_action.py`` removes exactly those ids, from the derived index
keys only, once it is approved. An id that already has a pending, rejected or revision-requested proposal is not
proposed again -- a denial is a person's decision and stays one.

Two workers' start-up sweeps can run at once. ``uq_approvals_pending_category_stale_ids`` (migration 20261225_139)
refuses only a pending batch with the same category and the identical id list, which two sweeps of the same data
produce (the ids are sorted). Sweeps that saw different data can still file overlapping batches; approving one
removes only ids that are still gone.

Triggered by ``knowledge_factory._adopt_then_backfill``, the start-up step that also rebuilds the category
quarantine index: the builtin updater restarts the backend after an update, so every update re-runs the sweep.
"""

from __future__ import annotations

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from services.category_stale_ids_action import ACTION, register_category_stale_ids_action
from services.kb_cleanup_proposals import create_proposal_or_none, standing_contexts

logger = get_logger(__name__)

REQUESTED_BY = "category-stale-ids-sweep"

#: Most ids one proposal lists; a category with more gets several proposals, each naming every id it covers.
MAX_IDS_PER_PROPOSAL = env_int_clamped("AUTOBOT_CATEGORY_STALE_IDS_PER_PROPOSAL", 200, 1, 5000)

# Registered at import: the handler must be in place before any approve() can reach a proposal this module
# raised, and knowledge_factory imports this module at start-up.
register_category_stale_ids_action()


async def _already_proposed(db) -> dict[str, set[str]]:
    """``{category_id: ids}`` with a proposal that must not be repeated (pending, rejected or revision requested)."""
    seen: dict[str, set[str]] = {}
    for context in await standing_contexts(db, REQUESTED_BY, ACTION):
        if context.get("category_id"):
            seen.setdefault(str(context["category_id"]), set()).update(str(f) for f in context.get("fact_ids", []))
    return seen


async def _propose_one(db, service, category_id: str, fact_ids: list[str]) -> str | None:
    """File one batch; ``None`` when another worker's identical pending batch won the unique index."""
    approval = await create_proposal_or_none(
        db,
        service,
        requested_by=REQUESTED_BY,
        title=f"Drop {len(fact_ids)} stale fact id(s) from category {category_id}",
        description=(
            f"Category {category_id} still lists fact ids that are in neither the Redis fact store nor the "
            f"durable fact store. Approving removes them from the category's index keys only; no fact data is "
            f"touched. Ids: {', '.join(fact_ids)}"
        ),
        context={"action": ACTION, "category_id": category_id, "fact_ids": fact_ids},
    )
    return str(approval.id) if approval else None


async def propose_stale_category_ids(redis) -> list[str]:
    """Sweep the category indexes and raise proposals per category with new stale ids.

    Each proposal carries at most ``MAX_IDS_PER_PROPOSAL`` ids. Never removes anything.
    """
    from knowledge.category_stale_ids import find_stale_ids
    from services.approval_gate_service import ApprovalGateService
    from user_management.database import get_async_session_factory

    stale = await find_stale_ids(redis)
    if not stale:
        return []
    created = []
    async with get_async_session_factory()() as db:
        seen = await _already_proposed(db)
        service = ApprovalGateService(db)
        for category_id, ids in stale.items():
            fresh = [f for f in ids if f not in seen.get(category_id, set())]
            for start in range(0, len(fresh), MAX_IDS_PER_PROPOSAL):
                batch = fresh[start : start + MAX_IDS_PER_PROPOSAL]
                if approval_id := await _propose_one(db, service, category_id, batch):
                    created.append(approval_id)
    return created


async def propose_stale_category_ids_logged(redis) -> None:
    """Trigger for the start-up path, which must not fail on it: a failure is logged at error, the ids stay."""
    try:
        created = await propose_stale_category_ids(redis)
        if created:
            logger.info("Raised %d stale category id proposal(s) for review", len(created))
    except Exception as exc:
        logger.error("Could not raise stale category id proposals (nothing removed): %s", exc)
