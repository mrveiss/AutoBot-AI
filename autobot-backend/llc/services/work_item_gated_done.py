# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The review gate of the one done path: an agent's finish becomes a handoff (#21457, #21503)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from ..models.enums import WorkItemStatus, WorkItemType
from ..models.work_item import LLCWorkItem
from .authz import is_company_member
from .work_item_own_task import InvalidTransition, refuse_unheld_agent_move

_NO_NODE = "this agent has no org node, so a gated item cannot be handed to review"
_NO_REVIEWER = "A reviewer is required to initiate the handoff: it has none and no creator."
_REVIEWER_NOT_A_MEMBER = "The item's reviewer or creator is not a member of the company."
_BY_A_PERSON = " A person must hand it off."
_NOT_NAMED = "A work item enters review only with a named reviewer: hand it off to one."
_NOT_A_PERSON = "this credential is neither a person nor the agent holding the item"


class ReviewRefused(InvalidTransition):
    """A handoff to review that was refused; ``reason`` is a code a caller can branch on without parsing the text.

    It is an ``InvalidTransition``, so every caller that catches that keeps working (#21591).
    """

    NO_SERVICE = "no_handoff_service"
    NO_REVIEWER = "no_reviewer"
    NOT_A_MEMBER = "reviewer_not_a_member"
    NOT_THE_HOLDER = "not_the_holder"
    LACKS_ROLE = "reviewer_lacks_role"  # the policy's reviewer_role is not held by the reviewer (#21588)
    REVIEWER_NOT_NAMED = "reviewer_not_named"  # a move or create into review with nobody named (#21645)

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class DoneGate:
    """What a caller of ``transition_status`` brings to a move to done: the gate's services and who is finishing.

    ``agent_id`` is the agent node the credential resolves to; ``is_agent`` says the credential names an agent even
    when it has no node. ``local_person`` names the single local user when authentication is disabled: a person
    without a user id, who is never gated.
    """

    review_gate_svc: Optional[Any] = None
    handoff_svc: Optional[Any] = None
    agent_id: Optional[str] = None
    is_agent: bool = False
    local_person: Optional[str] = None

    def refuse_unheld(self, item: LLCWorkItem) -> None:
        """An agent caller changes only an item it holds, and never one waiting on its reviewer (#21586)."""
        refuse_unheld_agent_move(item, self.agent_id, self.is_agent)

    def finish_args(self, acting_user: Optional[uuid.UUID]) -> Dict[str, Any]:
        """The keyword arguments of ``WorkItemService.transition_to_done`` for this caller."""
        return {
            "acting_user": acting_user,
            "actor_user_id": str(acting_user) if acting_user is not None else self.local_person,
            "actor_agent_id": self.agent_id,
            "review_gate_svc": self.review_gate_svc,
            "handoff_svc": self.handoff_svc,
            "is_agent": self.is_agent,
        }


def default_gate() -> DoneGate:
    """The gate a move to done gets when its caller brings none: the shared services, no agent, no person."""
    from .accessors import done_gate_for  # lazy: the accessors import the services that import this module

    return done_gate_for()


def item_reviewer(item: LLCWorkItem) -> Optional[str]:
    """Who reviews a finished item: its own reviewer, else the person who created it (#21503)."""
    found = item.reviewer_user_id or item.created_by_user_id
    return str(found) if found else None


async def hand_off_for_review(
    handoff_svc: Optional[Any],
    session: AsyncSession,
    item: LLCWorkItem,
    company_id: str,
    agent_id: str,
    refusal: Optional[str] = None,
) -> LLCWorkItem:
    """Move the item to review through ``HandoffService.agent_to_human``, naming the arguments it declares.

    The gate blocks the agent's done, so the item must go to a current member of the company: with no handoff
    service, no reviewer, a reviewer who is not a member or lacks the policy's role, or an agent that does not
    hold the item the transition is refused, never completed past the gate. *refusal* opens the message of a
    caller that asked for review rather than done.
    """
    from .handoff import HandoffNotAllowed, ReviewerLacksRole  # lazy: the handoff module pulls in llc.kb (#13057)

    work_item_id = str(item.id)
    refusal = refusal or f"Work item {work_item_id} requires human review before it can be marked done. "
    if handoff_svc is None:
        raise ReviewRefused(refusal + "No HandoffService available to initiate handoff.", ReviewRefused.NO_SERVICE)
    reviewer = item_reviewer(item)
    if not reviewer:
        raise ReviewRefused(refusal + _NO_REVIEWER + _BY_A_PERSON, ReviewRefused.NO_REVIEWER)
    if not await is_company_member(session, company_id, reviewer):
        raise ReviewRefused(refusal + _REVIEWER_NOT_A_MEMBER + _BY_A_PERSON, ReviewRefused.NOT_A_MEMBER)
    try:
        return await handoff_svc.agent_to_human(
            session, work_item_id, agent_id=agent_id, reviewer_user_id=reviewer, company_id=company_id
        )
    except ReviewerLacksRole as exc:  # must precede HandoffNotAllowed, its base class, or this reason is never reached
        raise ReviewRefused(f"{refusal}{exc}.{_BY_A_PERSON}", ReviewRefused.LACKS_ROLE) from exc
    except HandoffNotAllowed as exc:
        raise ReviewRefused(str(exc), ReviewRefused.NOT_THE_HOLDER) from exc


async def enter_review(
    session: AsyncSession, item: LLCWorkItem, new_status: WorkItemStatus, company_id: str, gate: Optional[DoneGate]
) -> Optional[LLCWorkItem]:
    """A status move into review: an agent's ask becomes a handoff (returned); anyone else needs a named reviewer.

    ``None`` when the move may go on. The handoff names the item's reviewer, else its creator, as a gated done does.
    """
    if new_status != WorkItemStatus.IN_REVIEW:
        return None
    if gate is not None and gate.is_agent and gate.agent_id is not None:
        refusal = f"Work item {item.id} cannot go to review. "
        return await hand_off_for_review(gate.handoff_svc, session, item, company_id, gate.agent_id, refusal)
    await refuse_unnamed_review(session, item, new_status, company_id, gate.review_gate_svc if gate else None)
    return None


async def refuse_unnamed_review(
    session: AsyncSession,
    item: LLCWorkItem,
    new_status: WorkItemStatus,
    company_id: str,
    review_gate_svc: Optional[Any] = None,
) -> None:
    """Refuse a write of review on an item that names no usable reviewer (#21645): a member with the policy's role.

    Called in the writer's own transaction, on the locked row (or the row being created).
    """
    if new_status != WorkItemStatus.IN_REVIEW:
        return
    if item.reviewer_user_id is None:
        raise ReviewRefused(_NOT_NAMED, ReviewRefused.REVIEWER_NOT_NAMED)
    reviewer = str(item.reviewer_user_id)
    if not await is_company_member(session, company_id, reviewer):
        raise ReviewRefused(_REVIEWER_NOT_A_MEMBER, ReviewRefused.NOT_A_MEMBER)
    gate_svc: Any = review_gate_svc or default_gate().review_gate_svc
    role = await gate_svc.missing_reviewer_role(session, company_id, WorkItemType(item.type), reviewer)
    if role is not None:
        message = f"This review needs a reviewer with the {role!r} role: hand it off to one."
        raise ReviewRefused(message, ReviewRefused.LACKS_ROLE)


async def review_outcome(
    session: AsyncSession,
    item: LLCWorkItem,
    company_id: str,
    gate: DoneGate,
    who: tuple,
    acting_user: Optional[uuid.UUID],
) -> Optional[LLCWorkItem]:
    """The item in review when the gate takes this finish, ``None`` when the finish may go ahead.

    A person, or a board override, is never gated. Anyone else finishing a gated type is refused unless
    it is the agent holding the item, whose finish becomes a handoff. A caller with no gate is refused.
    *who* is (agent id, user id, board override); a user id or *acting_user* makes the caller a person.
    """
    _agent, user_id, is_board_override = who
    if user_id is not None or acting_user is not None or is_board_override:
        return None
    if gate.review_gate_svc is None:
        raise InvalidTransition(f"Work item {item.id} cannot be marked done: no review gate was supplied.")
    requires, _role = await gate.review_gate_svc.requires_review(session, company_id, WorkItemType(item.type))
    if not requires:
        return None
    if gate.agent_id is None:
        why = _NO_NODE if gate.is_agent else _NOT_A_PERSON
        raise InvalidTransition(f"Work item {item.id} requires human review before it can be marked done: {why}.")
    return await hand_off_for_review(gate.handoff_svc, session, item, company_id, gate.agent_id)
