# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one way a maintenance route asks for a knowledge delete: it proposes, it never deletes (#21383, #17038).

Same attribution rule as the collection routes and the wipe: an admin who is a user. The operator script, which
cannot authenticate, files on the operator channel, as the wipe's does (#23099). A proposal that is waiting is
never changed: the answer names it and says that it has to be decided first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from services.kb_collection_delete_request import require_human_admin_requester
from services.kb_maintenance_candidates import find_candidates
from services.kb_maintenance_delete_action import (
    ACTION,
    build_maintenance_plan,
    propose_maintenance_delete,
    undecided_maintenance_proposal,
)
from services.kb_wipe_action import CHANNEL_API, CHANNEL_OPERATOR

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval


async def request_maintenance_delete(
    kb: Any,
    current_user: dict,
    session: "AsyncSession",
    selector: dict,
    found: tuple[list[list[str]], list[dict]] | None = None,
) -> dict:
    """Propose removing what *selector* covers now. Deletes nothing.

    *found* is what ``find_candidates`` would answer, for a caller that has just scanned.
    """
    requester = require_human_admin_requester(current_user)
    entries, left = found if found is not None else await find_candidates(kb, selector)
    kept = {"preserved_count": len(left), "preserved_facts": left[:20]} if left else {}
    owner = current_user.get("username") or requester
    return {**await _file(session, selector, entries, requester, owner, CHANNEL_API), **kept}


async def request_operator_delete(
    session: "AsyncSession", selector: dict, entries: list[list[str]], operator: str
) -> dict:
    """Propose *entries* for the operator script; *operator* is the login name. Deletes nothing."""
    return await _file(session, selector, entries, operator, operator, CHANNEL_OPERATOR)


async def _file(
    session: "AsyncSession", selector: dict, entries: list[list[str]], requester: str, owner: str, channel: str
) -> dict:
    """The answer to a request: the proposal that is waiting, nothing to do, or the one raised now."""
    if (waiting := await undecided_maintenance_proposal(session, selector["operation"])) is not None:
        return _decide_first(waiting, entries)
    if not entries:
        return {"status": "success", "proposed_count": 0, "message": "Nothing to remove"}
    plan = build_maintenance_plan(selector, entries)
    approval = await propose_maintenance_delete(session, requester, owner, plan, channel=channel)
    message = "Removal proposed; nothing is deleted until a human approves it in the Approvals inbox"
    if plan["remaining"]:
        message += f". {plan['remaining']} more entries are not in this proposal"
    return {**_answer(approval, plan["total"], message), "remaining_count": plan["remaining"]}


def _answer(approval: "Approval", listed: int, message: str) -> dict:
    return {
        "status": "pending_approval",
        "approval_id": str(approval.id),
        "approval_status": approval.status,
        "action": ACTION,
        "proposed_count": listed,
        "message": message,
    }


def _decide_first(waiting: "Approval", entries: list[list[str]]) -> dict:
    """Answer with the waiting proposal, untouched, and say how far it is from what is found now."""
    context: Any = waiting.context or {}
    plan = context.get("plan") or {}
    listed = {tuple(entry) for entry in plan.get("entries") or []}
    now = {tuple(entry) for entry in entries}
    gone, new = len(listed - now), len(now - listed)
    message = "A removal proposal for this operation is waiting; it has to be decided first. Nothing was changed"
    if gone or new:
        message += f". {gone} of its entries no longer match and {new} found now are not in it"
    return {**_answer(waiting, len(listed), message), "differing_count": gone + new}
