# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may edit a card (#15765, #15767). One check, :func:`may_edit_card`, for every route that edits one.

In order: a platform admin; a member of the company who is its owner or admin; then, for a card with a recorded
creator, the creator and the creator's managers at depth one and two; then a live project grant on the card's
project. A card with no recorded creator stops at the admins (:func:`_without_creator`).

Managers come from line management and from live projects together. Depth one is the line manager, the manager of
each project the creator is a member of, and the lead of each project the creator manages. Depth two is the line
manager of each depth-one holder, and the lead above a depth-one project manager. The walk goes no further from a
lead. Organisation wins: a project line naming someone the creator is above in line management gives nothing.

The actor is the signed-in person. An agent acting for a person is checked as that person (#15781).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.enums import RoleHolderType
from ..models.reporting_line import LLCReportingLine
from ..models.sprint import LLCProject
from .authz import GRANTING_ROLES, NotAuthorisedError, membership_role
from .project_scope import holds_capability
from .project_team import ProjectTeamService
from .reporting_line import Holder, ReportingLineService, holder_in_company


class CardEditRefused(NotAuthorisedError):
    """The signed-in user may not edit this card."""

    public_detail = "You may not edit this card"


@dataclass(frozen=True)
class CardRef:
    """What the check needs to know about one card."""

    entity_type: str
    company_id: uuid.UUID
    created_by: Optional[Holder]
    project_id: Optional[uuid.UUID]


@dataclass(frozen=True)
class EditDecision:
    allowed: bool
    reason: str


def is_creator(created_by_user_id: Optional[uuid.UUID], actor_user_id: Optional[uuid.UUID]) -> bool:
    """Whether the signed-in user made the card. A card with no recorded creator is nobody's.

    A NULL creator must deny, never match: ``not created_by or created_by == actor`` has the same shape and gives
    every caller authorship of every card made before creators were recorded (#15764).
    """
    return created_by_user_id is not None and actor_user_id is not None and created_by_user_id == actor_user_id


def _without_creator() -> EditDecision:
    """A card with no recorded creator (made before #15764): owners and admins only.

    The one place that says so; who else may edit such a card is decided here.
    """
    return EditDecision(False, "no_creator")


async def lock_card_rights(session: AsyncSession, company_id: uuid.UUID, actor_user_id: Optional[uuid.UUID]) -> None:
    """Hold what an edit decision reads until the caller's transaction ends. Call before reading the card.

    The order is the one project writes use: the actor's membership, then projects. Reporting lines come last.
    A line, team or grant change then waits for the edit, or the edit sees it. A line added for someone who had
    none is not held back.
    """
    if actor_user_id is not None:
        await membership_role(session, company_id, actor_user_id, for_update=True)
    for model in (LLCProject, LLCReportingLine):
        stmt = select(model.id).where(model.company_id == company_id).order_by(model.id)
        await session.execute(stmt.with_for_update(read=True))


async def _present(session: AsyncSession, company_id: uuid.UUID, holders: Iterable[Holder]) -> List[Holder]:
    """Those still in the company: a manager, lead or member who left counts for nothing."""
    return [holder for holder in holders if await holder_in_company(session, company_id, holder)]


async def _line_managers(session: AsyncSession, company_id: uuid.UUID, subject: Holder) -> List[Holder]:
    chain = await ReportingLineService().chain_up(session, company_id, subject, max_depth=1)
    return await _present(session, company_id, chain.managers)


async def _project_holder(
    session: AsyncSession, company_id: uuid.UUID, holder: Optional[Holder], *below: Holder
) -> bool:
    """Whether a project line up to *holder* counts: named, in the company, and above nobody it would invert."""
    if holder is None or holder in below or not await holder_in_company(session, company_id, holder):
        return False
    lines = ReportingLineService()
    for subject in below:
        if await lines.is_line_ancestor(session, company_id, subject, holder):
            return False
    return True


async def authority_set(session: AsyncSession, company_id: uuid.UUID, subject: Holder) -> Dict[Holder, int]:
    """Everyone with authority over *subject*'s cards, with the depth (1 or 2) they are reached at."""
    if not await holder_in_company(session, company_id, subject):
        return {}
    teams = ProjectTeamService()
    first = await _line_managers(session, company_id, subject)
    above_managers: List[Holder] = []
    for edge in await teams.project_edges_of(session, company_id, subject):
        if await _project_holder(session, company_id, edge.manager, subject):
            first.append(edge.manager)
            if await _project_holder(session, company_id, edge.lead, subject, edge.manager):
                above_managers.append(edge.lead)
    leads = [
        lead
        for lead in await teams.leads_over_manager(session, company_id, subject)
        if await _project_holder(session, company_id, lead, subject)
    ]
    second = [m for holder in first for m in await _line_managers(session, company_id, holder)]
    found = {holder: 2 for holder in second + above_managers}
    found.update({holder: 1 for holder in first + leads})
    found.pop(subject, None)
    return found


class CardAccess:
    """Decisions for one actor in one company: a list of cards walks each creator and asks each project once."""

    def __init__(self, company_id: uuid.UUID, actor_user_id: Optional[uuid.UUID], *, platform_admin: bool) -> None:
        self._company_id = company_id
        self._actor = actor_user_id
        self._platform_admin = platform_admin
        self._role: Optional[str] = None
        self._authority: Dict[Holder, Dict[Holder, int]] = {}
        self._grants: Dict[Tuple[Optional[uuid.UUID], str], bool] = {}

    async def decide(self, session: AsyncSession, card: CardRef) -> EditDecision:
        if card.company_id != self._company_id:
            return EditDecision(False, "other_company")
        if self._platform_admin:
            return EditDecision(True, "platform_admin")
        if self._actor is None:
            return EditDecision(False, "not_signed_in")
        if self._role is None:
            found = await membership_role(session, self._company_id, self._actor, for_update=False)
            self._role = found or ""
        if not self._role:
            return EditDecision(False, "not_a_member")
        if self._role in GRANTING_ROLES:
            return EditDecision(True, "company_admin")
        if card.created_by is None:
            return _without_creator()
        return await self._by_relation(session, card, Holder(type=RoleHolderType.USER.value, id=self._actor))

    async def _by_relation(self, session: AsyncSession, card: CardRef, actor: Holder) -> EditDecision:
        if card.created_by.type == actor.type and is_creator(card.created_by.id, actor.id):
            return EditDecision(True, "creator")
        if card.created_by not in self._authority:
            self._authority[card.created_by] = await authority_set(session, self._company_id, card.created_by)
        depth = self._authority[card.created_by].get(actor)
        if depth is not None:
            return EditDecision(True, f"manager_depth_{depth}")
        asked = (card.project_id, f"{card.entity_type}.write")
        if asked not in self._grants:
            self._grants[asked] = await holds_capability(session, self._company_id, actor, *asked)
        if self._grants[asked]:
            return EditDecision(True, "project_grant")
        return EditDecision(False, "no_right")


async def may_edit_card(
    session: AsyncSession,
    company_id: uuid.UUID,
    actor_user_id: Optional[uuid.UUID],
    card: CardRef,
    *,
    platform_admin: bool = False,
) -> EditDecision:
    """The one check for editing a card."""
    return await CardAccess(company_id, actor_user_id, platform_admin=platform_admin).decide(session, card)
