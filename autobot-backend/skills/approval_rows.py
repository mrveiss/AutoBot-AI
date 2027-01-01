# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Skill approvals are rows of the ``approvals`` table with source ``skill_governance`` (#13421).

The row is the decision: ``api/skills_governance.py`` lists, decides and promotes from it. Older rows
of the ``skill_approvals`` table (the skills SQLite store) are only read here, never written: pending
ones are copied into the record at startup, and an approved one still allows its promotion.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.risk_tier import RiskTier
from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalSource, ApprovalStatus, ApprovalType
from services.approval_gate_service import ApprovalGateService
from skills.db import skills_session_context
from skills.models import SkillApproval
from user_management.database import get_async_session_factory

logger = get_logger(__name__)

SOURCE = ApprovalSource.SKILL_GOVERNANCE.value
#: Generic on purpose, like every sourced approval's title.
SKILL_APPROVAL_TITLE = "Skill activation waiting for approval"
#: Rows read per query while collecting every pending request.
_PAGE_SIZE = 200


def skill_record_id(approval_id: str) -> uuid.UUID:
    """The record's id for a skill approval id; an older row keeps its own, so a second copy collides."""
    try:
        return uuid.UUID(approval_id)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_URL, f"skill_approvals:{approval_id}")


async def file_skill_approval(
    approval_id: str,
    skill_id: str,
    requested_by: str,
    reason: str,
    *,
    skill_name: str | None = None,
    requested_at: datetime | None = None,
) -> None:
    """Write the pending row. A failed write raises, so no caller gets an id without a row (#8734)."""
    asked_at = requested_at or now_utc()
    if asked_at.tzinfo is None:  # SQLite hands back the UTC time without its zone
        asked_at = asked_at.replace(tzinfo=timezone.utc)
    context = {"skill_id": skill_id, "requested_by": requested_by, "reason": reason}
    context["requested_at"] = asked_at.isoformat()
    if skill_name:
        context["skill_name"] = skill_name
    async with get_async_session_factory()() as db:
        await ApprovalGateService(db).create_approval(
            title=SKILL_APPROVAL_TITLE,
            approval_type=ApprovalType.WORKFLOW_GATE.value,
            requested_by_agent=requested_by,
            description=reason,
            context=context,
            source=SOURCE,
            risk_tier=RiskTier.HIGH.value,
            approval_id=skill_record_id(approval_id),
        )


def _list_item(row: Approval) -> Dict[str, Any]:
    context = row.context or {}
    return {
        "id": str(row.id),
        "skill_id": context.get("skill_id", ""),
        "requested_by": context.get("requested_by"),
        "requested_at": context.get("requested_at"),
        "reason": context.get("reason"),
        "status": row.status,
    }


async def pending_skill_approvals(db: AsyncSession) -> List[Dict[str, Any]]:
    """Every pending skill approval, oldest request first; the calling route admits administrators only."""
    service = ApprovalGateService(db)
    rows: List[Approval] = []
    while True:
        page = await service.list_pending(viewer=None, is_admin=True, source=SOURCE, limit=_PAGE_SIZE, offset=len(rows))
        rows.extend(page)
        if len(page) < _PAGE_SIZE:
            break
    return sorted((_list_item(row) for row in rows), key=lambda item: item["requested_at"] or "")


async def find_skill_record(db: AsyncSession, approval_id: str) -> Approval | None:
    """The skill approval with this id; ``None`` for an unknown id and for another source's row."""
    row = await ApprovalGateService(db).get(skill_record_id(approval_id))
    return row if row is not None and row.source == SOURCE else None


async def skill_has_approved_record(db: AsyncSession, skill_id: str) -> bool:
    """Whether the record holds an approved request for this skill."""
    rows = await ApprovalGateService(db).list_approvals(
        status=ApprovalStatus.APPROVED.value,
        source=SOURCE,
        limit=1,
        extra_where=(Approval.context["skill_id"].astext == skill_id,),
    )
    return bool(rows)


async def _is_recorded(approval_id: str) -> bool:
    async with get_async_session_factory()() as db:
        return await db.get(Approval, skill_record_id(approval_id)) is not None


async def _copy_one(row: SkillApproval) -> bool:
    """Copy one older pending row; False when the record already has it."""
    if await _is_recorded(row.id):
        return False
    try:
        await file_skill_approval(row.id, row.skill_id, row.requested_by, row.reason, requested_at=row.requested_at)
    except IntegrityError:
        if not await _is_recorded(row.id):
            raise
        return False  # another process copied it between the read and the write
    return True


async def _withdraw_copy(approval_id: str) -> None:
    """Withdraw the copy of an older row that is no longer pending; a no-op unless a pending copy exists."""
    async with get_async_session_factory()() as db:
        await ApprovalGateService(db).withdraw(skill_record_id(approval_id))


async def copy_pending_skill_approvals() -> int:
    """Copy older pending rows into the record; safe to repeat and to run in two processes at once.

    A copy still pending whose older row has since been decided is withdrawn. The older rows are read and
    left as they are. Returns how many were copied.
    """
    async with skills_session_context() as session:
        older = (await session.execute(select(SkillApproval))).scalars().all()
    copied = 0
    for row in older:
        try:
            if row.status == ApprovalStatus.PENDING.value:
                copied += await _copy_one(row)
            else:
                await _withdraw_copy(row.id)
        except Exception:
            logger.exception("Skill approval %s not brought into step with the approval record", row.id)
    if copied:
        logger.info("Copied %d pending skill approvals into the approval record", copied)
    return copied
