# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Durable removal of a disposed project's code source (#22642).

``project_disposal.dispose`` records the owed removal in ``llc_code_source_removals`` in the same
transaction as the project delete, and :func:`drain_removals` performs it after the commit and retries
until the source is gone. A failed commit rolls the entry back with the project, so no source is removed;
a failed removal keeps the entry. After ``AUTOBOT_LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS`` failures an entry
is marked stuck, kept, counted, and raised as one pending approval per company for a person (#17038); it is never dropped.

The source-store record is the source of truth for "is it gone": ``delete_source_and_cleanup`` returns False
both for a missing source and for a failed cleanup, so success is re-read from the store, not inferred.
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc
from llc.models.code_source_removal import LLCCodeSourceRemoval as Entry
from llc.models.enums import ApprovalStatus, ApprovalType
from llc.services.approval import ApprovalService
from models.approval import Approval

logger = get_logger(__name__)

#: Failed removals an entry may accumulate before it is marked stuck and proposed to a person.
LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS = env_int_clamped("AUTOBOT_LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS", 10, min_v=1)
#: Seconds an entry waits after a failed attempt before it is retried.
LLC_CODE_SOURCE_REMOVAL_RETRY_SECONDS = env_int_clamped("AUTOBOT_LLC_CODE_SOURCE_REMOVAL_RETRY_SECONDS", 300, min_v=30)
#: Entries claimed per drain, so one sweep tick has a bounded amount of work.
MAX_REMOVALS_PER_DRAIN = 50

#: Marks the proposal this module raises, and the requester recorded on it (there is no agent UUID to invent).
PROPOSAL_KIND = "code_source_removal_stuck"
PROPOSAL_REQUESTER = "llc-code-source-removal"


def enqueue_removal(session: AsyncSession, project: Any, code_source_id: str) -> Entry:
    """Record the owed removal in the caller's transaction; it commits or rolls back with the project delete."""
    entry = Entry(
        id=uuid.uuid4(), project_id=project.id, company_id=project.company_id, code_source_id=str(code_source_id)
    )
    session.add(entry)
    return entry


def _claim_statement() -> sa.Select:
    """Entries due now, oldest attempt first, locked against a concurrent drain."""
    retry_before = now_utc() - timedelta(seconds=LLC_CODE_SOURCE_REMOVAL_RETRY_SECONDS)
    return (
        sa.select(Entry)
        .where(Entry.stuck_at.is_(None), sa.or_(Entry.last_attempt_at.is_(None), Entry.last_attempt_at <= retry_before))
        .order_by(Entry.last_attempt_at.asc().nulls_first(), Entry.created_at)
        .limit(MAX_REMOVALS_PER_DRAIN)
        .with_for_update(skip_locked=True)
    )


async def _remove_source(code_source_id: str) -> str | None:
    """Delete the source's clone and index; returns None when it is gone, else a failure reason.

    A source shared with other users is unlinked only, never deleted (as ``dispose`` did before).
    """
    from api.codebase_analytics.source_service import delete_source_and_cleanup  # noqa: PLC0415
    from api.codebase_analytics.source_storage import get_source  # noqa: PLC0415

    source = await get_source(code_source_id)
    if source is None:
        return None
    if getattr(source, "shared_with", None):
        logger.info("Source %s is shared; unlinking only (not deleting)", code_source_id)
        return None
    await delete_source_and_cleanup(code_source_id, source)
    return None if await get_source(code_source_id) is None else "source still present after cleanup"


def _record_failure(entry: Entry, reason: str) -> None:
    entry.last_error = reason[:500]
    logger.error("#22642: code source removal %s failed (attempt %s): %s", entry.id, entry.attempts, reason)
    if entry.attempts >= LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS:
        entry.stuck_at = now_utc()
        logger.error(
            "#22642: code source removal %s is stuck after %s attempts; proposed for review", entry.id, entry.attempts
        )


async def _attempt(session: AsyncSession, entry: Entry) -> bool:
    entry.attempts = (entry.attempts or 0) + 1
    entry.last_attempt_at = now_utc()
    try:
        failure = await _remove_source(entry.code_source_id)
    except Exception as exc:  # noqa: BLE001 - a failed removal is recorded and retried, never lost
        # The entry and the reviewer's payload carry the type only: a message can hold paths or addresses.
        logger.error("#22642: code source removal %s raised", entry.id, exc_info=True)
        failure = type(exc).__name__
    if failure is not None:
        _record_failure(entry, failure)
        return False
    await session.delete(entry)
    return True


async def drain_removals(session: AsyncSession) -> dict[str, int]:
    """Claim and attempt the due entries; returns ``{removed, failed, stuck}``.

    Commits. An entry another worker holds is not seen (SKIP LOCKED), so a lost race drains nothing.
    """
    entries = list((await session.execute(_claim_statement())).scalars().all())
    removed = 0
    for entry in entries:
        removed += await _attempt(session, entry)
    await session.commit()
    stuck = await session.scalar(sa.select(sa.func.count()).select_from(Entry).where(Entry.stuck_at.is_not(None)))
    return {"removed": removed, "failed": len(entries) - removed, "stuck": int(stuck or 0)}


async def _companies_awaiting_review(session: AsyncSession) -> set:
    """Companies that already hold a pending proposal from this module."""
    pending = await session.execute(
        sa.select(Approval.company_id).where(
            Approval.requested_by_agent == PROPOSAL_REQUESTER,
            Approval.approval_type == ApprovalType.DESTRUCTIVE_ACTION.value,
            Approval.status == ApprovalStatus.PENDING.value,
        )
    )
    return set(pending.scalars().all())


def _proposal_payload(rows: list[Entry]) -> dict[str, Any]:
    return {
        "kind": PROPOSAL_KIND,
        "summary": f"Review {len(rows)} code source removal(s) that could not be completed",
        "count": len(rows),
        "removals": [
            {"project_id": str(r.project_id), "code_source_id": r.code_source_id, "error": r.last_error}
            for r in rows[:20]
        ],
        "proposed_at": datetime.now(timezone.utc).isoformat(),
    }


async def propose_stuck(session: AsyncSession) -> list:
    """Raise one pending approval PER COMPANY naming only that company's stuck entries; delete nothing.

    Returns them unpublished. The caller commits, then calls ``ApprovalService().publish_requested`` on each.
    """
    stuck = sa.select(Entry).where(Entry.stuck_at.is_not(None)).order_by(Entry.created_at)
    by_company: dict[Any, list[Entry]] = {}
    for row in (await session.execute(stuck)).scalars().all():
        by_company.setdefault(row.company_id, []).append(row)
    if not by_company:
        return []
    waiting = await _companies_awaiting_review(session)
    return [
        await ApprovalService().request_approval(
            session,
            company_id=company_id,
            gate_type=ApprovalType.DESTRUCTIVE_ACTION,
            payload=_proposal_payload(rows),
            requested_by=PROPOSAL_REQUESTER,
        )
        for company_id, rows in by_company.items()
        if company_id not in waiting
    ]
