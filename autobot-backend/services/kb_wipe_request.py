# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one way a product route asks for a knowledge wipe: it proposes, it never deletes (#21048, #17038).

Every route that used to empty the knowledge base (the admin route, ``POST /knowledge_base/clear_all`` and
the MCP vector ``flush`` operation) calls :func:`request_kb_wipe`, so the same operation behaves the same on
every route: only an admin who is a user may ask, the answer is the pending approval's reference, and the
deletion itself runs only after a human approves it (``services.kb_wipe_action``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from autobot_shared.approval_four_eyes import requester_id
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.logging_manager import get_logger
from knowledge.chroma_settings import VectorsWouldBeHidden
from services.kb_wipe_action import ACTION, plan_kb_wipe, propose_kb_wipe

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

#: A fixed text: which path, collection and counts are involved goes to the log, not to the client (#17601).
_VECTORS_HIDDEN = (
    "A wipe would miss vectors: the memory.chromadb settings hide some that are still stored, or they changed after "
    "the knowledge base started. Check memory.chromadb.path and memory.chromadb.collection_name, then restart the "
    "backend. The backend log has the details. Nothing was changed."
)


def _refuse(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, detail)


def require_human_requester(current_user: dict) -> str:
    """The user id of a caller who is a person; 403 otherwise. It makes NO admin decision (#21383).

    The proposal must name a person, because the approver is checked against that person (four eyes). A service
    key or a run token is refused before any plan is read or proposal row exists. The admin decision is the
    caller's: the route's ``check_admin_permission`` and, where a service function is called directly,
    ``is_admin_role`` (#16333). A chat or agent run carries its user's id, so the id alone does not tell them
    apart: the run token is refused by how it authenticated (#18122).
    """
    if current_user.get("auth_method") == "run_jwt":
        raise _refuse("A chat or agent run cannot file this proposal; a signed-in person must")
    requester = current_user.get("id") or current_user.get("user_id")
    if not requester:
        raise _refuse("The proposal cannot be attributed to a verified user")
    if requester_id(str(requester)) is None:
        raise _refuse("The proposal needs a requester that is a user id")
    return str(requester)


async def planned_kb_wipe() -> dict:
    """What a wipe would delete; 409 where the ``memory.chromadb`` settings hide vectors (#23767)."""
    try:
        return await plan_kb_wipe()
    except VectorsWouldBeHidden as refused:
        logger.warning("Knowledge wipe refused: %s", refused)
        raise HTTPException(status.HTTP_409_CONFLICT, _VECTORS_HIDDEN) from refused


async def request_kb_wipe(current_user: dict, session: "AsyncSession") -> dict:
    """Propose (or reuse) the pending wipe approval for an admin user and return its reference. Deletes nothing."""
    if not is_admin_role(current_user.get("role")):
        raise _refuse("Requesting a knowledge wipe needs the admin role")
    requester = require_human_requester(current_user)
    approval = await propose_kb_wipe(session, requester, await planned_kb_wipe())
    return {"approval_id": str(approval.id), "status": approval.status, "action": ACTION}


async def request_vector_flush(current_user: dict, session: "AsyncSession") -> dict:
    """The MCP ``flush`` operation: a wipe PROPOSAL in the MCP answer shape; no database is flushed."""
    try:
        proposal = await request_kb_wipe(current_user, session)
    except HTTPException as refused:
        return {"success": False, "operation": "flush", "error": str(refused.detail)}
    return {"success": True, "operation": "flush", "message": "Wipe requested; awaiting approval", **proposal}
