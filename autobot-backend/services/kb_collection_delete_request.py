# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one way a collection route asks for a knowledge delete: it proposes, it never deletes (#21383, #17038).

``DELETE /collections/{id}`` and ``POST /collections/{id}/bulk-delete`` call these for every caller, human or
agent. The answer is the pending approval's reference; the deletion itself runs only after a human approves it
(``services.kb_collection_delete_action``). Same attribution rule as the wipe: an admin who is a user.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException
from pydantic import BaseModel

from autobot_shared.auth.permissions import is_admin_role
from services.kb_collection_delete_action import (
    BULK_DELETE,
    COLLECTION_ID_RE,
    DELETE,
    DOCUMENTS_DELETE,
    CollectionOp,
    count_collection_facts,
    plan_collection_delete,
    plan_selected_facts_delete,
    propose,
    selected_facts_preview,
)
from services.kb_wipe_request import require_human_requester

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


#: Why a selected-facts request is not filed without a signing secret: each process would pin the texts with a key of
#: its own, and an approval handled by another one would read every fact as changed.
_NO_PINNING_KEY = (
    "AUTOBOT_JWT_SECRET (or SECRET_KEY) is not set, so the texts of the selected facts cannot be pinned for "
    "approval; nothing was filed or deleted"
)


class KnowledgeCollectionDeleteProposal(BaseModel):
    """Answer of the two collection delete routes: a proposal (or, without confirm, a read-only preview)."""

    status: str
    collection_id: str
    facts_in_collection: int
    approval_id: str | None = None
    approval_status: str | None = None
    action: str | None = None
    confirm_required: bool = False
    message: str


class KnowledgeSelectedFactsDeleteProposal(BaseModel):
    """Answer of the selected-facts delete route: a proposal for approval, never a deletion (#21886)."""

    status: str
    facts_selected: int
    approval_id: str
    approval_status: str | None = None
    action: str
    message: str


def _human_admin_requester(current_user: dict) -> str:
    """The requesting human admin; 403 for a non-admin or a service key (no proposal is filed for either)."""
    if not is_admin_role(current_user.get("role")):
        raise HTTPException(403, "Requesting a knowledge deletion needs the admin role")
    return require_human_requester(current_user)


def _require_pinning_key() -> None:
    """503 when the server has no configured key to pin the texts with; nothing is filed."""
    from services.ai_line_enforcement import fingerprint_key_is_configured  # deferred, as in mcp_approval_grant

    if not fingerprint_key_is_configured():
        raise HTTPException(503, {"code": "signing_secret_missing", "message": _NO_PINNING_KEY})


async def _propose(
    op: CollectionOp,
    kb,
    current_user: dict,
    session: "AsyncSession",
    cid: str,
    delete_facts: bool,
) -> dict:
    requester = _human_admin_requester(current_user)
    plan = await plan_collection_delete(op, kb, cid, delete_facts)
    if plan is None:
        raise HTTPException(404, f"Collection not found: {cid}")
    approval = await propose(session, op, requester, plan)
    return {
        "status": "pending_approval",
        "collection_id": cid,
        "facts_in_collection": plan["facts"],
        "approval_id": str(approval.id),
        "approval_status": approval.status,
        "action": op.action,
        "message": "Deletion proposed; nothing is deleted until a human approves it in the Approvals inbox",
    }


async def request_collection_delete(kb, current_user: dict, session: "AsyncSession", cid: str, delete_facts: bool):
    """Propose deleting a collection (and its facts when asked). Deletes nothing."""
    return await _propose(DELETE, kb, current_user, session, cid, delete_facts)


async def request_collection_bulk_delete(kb, current_user: dict, session: "AsyncSession", cid: str) -> dict:
    """Propose deleting every fact in a collection. Deletes nothing."""
    return await _propose(BULK_DELETE, kb, current_user, session, cid, False)


def _selected_ids(fact_ids: list[str]) -> list[str]:
    """The selected ids, de-duplicated and sorted; 400 for one that is not a well-formed fact id."""
    if any(COLLECTION_ID_RE.match(i) is None for i in fact_ids):
        raise HTTPException(400, "Invalid fact id format: only alphanumeric, hyphens, underscores")
    return sorted(set(fact_ids))


async def request_selected_facts_delete(kb, current_user: dict, session: "AsyncSession", fact_ids: list[str]) -> dict:
    """Propose deleting exactly the selected facts, from every collection they are in. Deletes nothing (#21886)."""
    requester = _human_admin_requester(current_user)
    ids = _selected_ids(fact_ids)
    _require_pinning_key()
    plan = await plan_selected_facts_delete(kb, ids)
    if plan["facts"] == 0:
        raise HTTPException(
            409, {"code": "selected_facts_gone", "message": "None of the selected facts exist any more"}
        )
    approval = await propose(session, DOCUMENTS_DELETE, requester, plan)
    return {
        "status": "pending_approval",
        "facts_selected": plan["facts"],
        "approval_id": str(approval.id),
        "approval_status": approval.status,
        "action": DOCUMENTS_DELETE.action,
        "message": "Deletion proposed; nothing is deleted until a human approves it in the Approvals inbox",
    }


async def request_bulk_delete(
    kb, current_user: dict, session: "AsyncSession", fact_ids: list[str], confirm: bool
) -> dict:
    """``DELETE /bulk``: without *confirm* a preview, with it a proposal naming the ids that exist (#24003).

    Deletes nothing. ``errors`` lists the asked ids that cannot be deleted because no such fact exists.
    """
    if confirm:
        _human_admin_requester(current_user)  # refuse a caller who may not ask before any fact is read
    ids = _selected_ids(fact_ids)
    existing = (await selected_facts_preview(kb, ids)).get("marks") or {}
    present = [i for i in ids if i in existing]
    missing = [i for i in ids if i not in existing]
    counts = {"deleted": 0, "not_found": len(missing), "errors": missing}
    if not confirm:
        message = f"Nothing was deleted or filed. Set confirm=true to ask approval to delete {len(present)} facts"
        return {
            **counts,
            "status": "preview",
            "facts_selected": len(present),
            "confirm_required": True,
            "message": message,
        }
    reply = await request_selected_facts_delete(kb, current_user, session, present or ids)  # none left: its 409
    return {**reply, **counts}


async def preview_collection_bulk_delete(kb, cid: str) -> dict:
    """Read only: what a bulk delete would remove, for a call without ``confirm``; 404 for an unknown collection."""
    facts = await count_collection_facts(kb, cid)
    if facts is None:
        raise HTTPException(404, f"Collection not found: {cid}")
    return {
        "status": "preview",
        "collection_id": cid,
        "facts_in_collection": facts,
        "confirm_required": True,
        "message": f"Set confirm=true to propose deleting {facts} facts; nothing is deleted until a human approves",
    }
