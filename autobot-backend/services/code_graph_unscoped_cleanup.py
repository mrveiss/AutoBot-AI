# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Legacy code-graph rows that carry no code source: a read-only report, removal only after approval (#21010).

Before #21010 the code-graph collection held nodes, edges and one provenance record with no registry
``source_id``. Every reader now filters by source, so those rows are already invisible; they are not
deleted, because no agent removes stored data on its own (#17038). ``scan_unscoped_records`` lists them
(read-only); ``delete_unscoped_records`` runs only from the post-approval handler, and re-reads the rows at
that moment so only a row that is STILL unscoped is removed -- a scoped row written since is never touched.
Scoped ids are namespaced per source, so a re-index never overwrites a legacy id.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from autobot_shared.logging_manager import get_logger
from services.approval_execution import ActionRefused, register_post_approval_action
from services.kb_cleanup_proposals import record_cleanup_outcome, require_context
from services.knowledge.code_graph_scope import is_graph_record, is_scoped_record

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "code_graph_unscoped_delete"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.knowledge_code_graph_cleanup"
#: Records read or deleted per store call, so a large graph is paged rather than held whole.
PAGE_SIZE = 2000
#: The reason of a delete that found nothing to remove: an explicit no-op, not a failure.
NOTHING_UNSCOPED = "no unscoped rows remain"


def collection_name() -> str:
    """The code-graph collection's name. Imported on use: the analytics package init is heavy (#17254)."""
    from api.codebase_analytics.storage import code_graph_collection_name  # noqa: PLC0415

    return code_graph_collection_name()


def _open_collection() -> Any:
    """The existing code-graph collection (never created here), or None."""
    from api.codebase_analytics.storage import get_existing_code_graph_collection  # noqa: PLC0415

    return get_existing_code_graph_collection()


@dataclass
class UnscopedReport:
    """Ids of the legacy rows. ``available`` False means the graph collection could not be read."""

    available: bool = True
    ids: list[str] = field(default_factory=list)


def _page(collection: Any, offset: int) -> tuple[list[str], list[dict]]:
    found = collection.get(limit=PAGE_SIZE, offset=offset, include=["metadatas"])
    return list(found.get("ids") or []), list(found.get("metadatas") or [])


def _scan_sync(collection: Any) -> list[str]:
    """Every graph record id whose metadata names no registry source, paging the whole collection."""
    unscoped: list[str] = []
    offset = 0
    while True:
        ids, metas = _page(collection, offset)
        unscoped += [i for i, m in zip(ids, metas) if is_graph_record(m) and not is_scoped_record(m)]
        if len(ids) < PAGE_SIZE:
            return unscoped
        offset += PAGE_SIZE


async def scan_unscoped_records() -> UnscopedReport:
    """List the legacy unscoped graph rows (read-only)."""
    collection = await asyncio.to_thread(_open_collection)
    if collection is None:
        return UnscopedReport(available=False)
    try:
        return UnscopedReport(ids=await asyncio.to_thread(_scan_sync, collection))
    except Exception as exc:  # an unreadable store is reported as unavailable, never as "nothing to clean"
        logger.warning("Could not scan the code graph for unscoped rows: %s", exc)
        return UnscopedReport(available=False)


def _delete_sync(collection: Any, ids: list[str], completed: list[int]) -> None:
    """Delete in pages; ``completed[0]`` counts the rows of the pages already deleted, even if a later page raises."""
    for start in range(0, len(ids), PAGE_SIZE):
        page = ids[start : start + PAGE_SIZE]
        collection.delete(ids=page)
        completed[0] += len(page)


async def delete_unscoped_records() -> tuple[int, str | None]:
    """Delete the rows still unscoped now; ``(deleted, reason)``. Only the approval handler calls this."""
    report = await scan_unscoped_records()
    if not report.available:
        return 0, "the code graph could not be read; nothing deleted"
    if not report.ids:
        return 0, NOTHING_UNSCOPED
    collection = await asyncio.to_thread(_open_collection)
    completed = [0]
    try:
        await asyncio.to_thread(_delete_sync, collection, report.ids, completed)
    except Exception as exc:
        logger.warning("Unscoped code-graph delete did not complete: %s", exc)
        return completed[0], (
            f"the delete did not complete ({type(exc).__name__}) after {completed[0]} of {len(report.ids)} "
            "row(s); the rest remain"
        )
    return len(report.ids), None


async def execute_unscoped_delete(approval: "Approval", session: "AsyncSession") -> None:
    """Delete the legacy rows an approved gate named, and record what happened (#22435).

    The outcome is recorded first, so a partial delete keeps its trail. A graph that cannot be read, a delete that
    stops part-way and a wrong collection then RAISE: the dispatcher reports an action that returns as ``done``, so
    returning would tell every completion subscriber a failed cleanup succeeded. A wrong collection is a refusal
    (``ActionRefused``), a storage failure a failure. An empty graph is an explicit no-op and is not raised.
    """
    (name,) = require_context(approval, "collection")
    wrong = name != collection_name()
    deleted, reason = (0, "wrong collection") if wrong else await delete_unscoped_records()
    done = reason == NOTHING_UNSCOPED or (deleted > 0 and reason is None)
    await record_cleanup_outcome(
        approval,
        session,
        operation="code_graph.unscoped_delete",
        done=done,
        resource=f"chroma:{name}",
        summary=f"Unscoped code-graph cleanup ({deleted} row(s))",
        reason=reason,
        partial=deleted > 0 and reason is not None,
    )
    if not done:
        raise (ActionRefused if wrong else RuntimeError)(reason)


def register_unscoped_delete() -> None:
    """Idempotent. Server-only and admin-decided: this approves deleting stored graph rows."""
    register_post_approval_action(
        ACTION, execute_unscoped_delete, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )
