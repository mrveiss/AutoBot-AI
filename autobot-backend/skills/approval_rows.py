# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Skill approvals are rows of the ``approvals`` table with source ``skill_governance`` (#13421).

The row is the decision: ``api/skills_governance.py`` lists, decides and promotes from it. Older rows
of the ``skill_approvals`` table (the skills SQLite store) are only read here, never written: pending
ones are copied into the record at startup, and an approved one still allows its promotion unless either
store holds a rejection of the same request.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Sequence, Set, Tuple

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
#: Rows read or matched per query.
_PAGE_SIZE = 200
#: ``requested_by`` of a community hub install request, in both stores. Such a request promotes no draft.
HUB_REQUESTER = "hub"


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
) -> None:
    """Write the pending row. A failed write raises, so no caller gets an id without a row (#8734)."""
    async with get_async_session_factory()() as db:
        await _create_row(db, approval_id, skill_id, requested_by, reason, skill_name=skill_name)


async def _create_row(
    db: AsyncSession,
    approval_id: str,
    skill_id: str,
    requested_by: str,
    reason: str,
    *,
    skill_name: str | None = None,
    requested_at: datetime | None = None,
) -> None:
    asked_at = requested_at or now_utc()
    if asked_at.tzinfo is None:  # SQLite hands back the UTC time without its zone
        asked_at = asked_at.replace(tzinfo=timezone.utc)
    context = {"skill_id": skill_id, "requested_by": requested_by, "reason": reason}
    context["requested_at"] = asked_at.isoformat()
    if skill_name:
        context["skill_name"] = skill_name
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


async def skill_record_decisions(db: AsyncSession, skill_id: str) -> Tuple[Set[uuid.UUID], Set[uuid.UUID]]:
    """Ids of the approved and of the rejected promotion requests the record holds for this skill."""
    query = select(Approval.id, Approval.status).where(
        Approval.source == SOURCE,
        Approval.company_id.is_(None),
        Approval.context["skill_id"].astext == skill_id,
        Approval.context["requested_by"].astext != HUB_REQUESTER,
        Approval.status.in_((ApprovalStatus.APPROVED.value, ApprovalStatus.REJECTED.value)),
    )
    rows = (await db.execute(query)).all()
    approved = {row_id for row_id, row_status in rows if row_status == ApprovalStatus.APPROVED.value}
    return approved, {row_id for row_id, _ in rows} - approved


def _record_batches(items: Sequence[Any]) -> Iterator[Sequence[Any]]:
    return (items[start : start + _PAGE_SIZE] for start in range(0, len(items), _PAGE_SIZE))


async def _ids_in_record(db: AsyncSession, ids: List[uuid.UUID]) -> Set[uuid.UUID]:
    """Which of *ids* the record already holds, in any status."""
    return set((await db.execute(select(Approval.id).where(Approval.id.in_(ids)))).scalars())


async def _copy_one(db: AsyncSession, row: SkillApproval) -> bool:
    """Copy one older pending row; False when it was not copied."""
    try:
        await _create_row(db, row.id, row.skill_id, row.requested_by, row.reason, requested_at=row.requested_at)
    except IntegrityError:
        await db.rollback()
        if await _ids_in_record(db, [skill_record_id(row.id)]):
            return False  # another process copied it between the read and the write
        logger.exception("Skill approval %s not copied into the approval record", row.id)
        return False
    except Exception:
        await db.rollback()
        logger.exception("Skill approval %s not copied into the approval record", row.id)
        return False
    return True


async def _copy_missing(db: AsyncSession, older_db: AsyncSession) -> int:
    """Copy the older pending rows the record does not hold yet."""
    query = select(SkillApproval).where(SkillApproval.status == ApprovalStatus.PENDING.value)
    copied = 0
    for batch in _record_batches((await older_db.execute(query)).scalars().all()):
        recorded = await _ids_in_record(db, [skill_record_id(row.id) for row in batch])
        for row in batch:
            if skill_record_id(row.id) not in recorded:
                copied += await _copy_one(db, row)
    return copied


async def _withdraw_decided_copies(db: AsyncSession, older_db: AsyncSession) -> None:
    """Withdraw each copy still pending whose older row has since been decided."""
    open_query = select(Approval.id).where(
        Approval.source == SOURCE,
        Approval.company_id.is_(None),
        Approval.status == ApprovalStatus.PENDING.value,
    )
    for batch in _record_batches((await db.execute(open_query)).scalars().all()):
        decided = select(SkillApproval.id).where(
            SkillApproval.id.in_([str(row_id) for row_id in batch]),
            SkillApproval.status != ApprovalStatus.PENDING.value,
        )
        for older_id in (await older_db.execute(decided)).scalars().all():
            try:
                await ApprovalGateService(db).withdraw(skill_record_id(older_id))
            except Exception:
                await db.rollback()
                logger.exception("Copy of skill approval %s not withdrawn", older_id)


async def copy_pending_skill_approvals() -> int:
    """Copy older pending rows into the record; safe to repeat and to run in two processes at once.

    A copy still pending whose older row has since been decided is withdrawn. The older rows are read and
    left as they are. Returns how many were copied.
    """
    async with skills_session_context() as older_db:
        async with get_async_session_factory()() as db:
            await _withdraw_decided_copies(db, older_db)
            copied = await _copy_missing(db, older_db)
    if copied:
        logger.info("Copied %d pending skill approvals into the approval record", copied)
    return copied
