# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Durable removal of a disposed project's code source (#22642).

``project_disposal.dispose`` records the owed removal in ``llc_code_source_removals`` in the same
transaction as the project delete, and :func:`drain_source_removals` performs it after the commit and retries
until the source is gone. A failed commit rolls the entry back with the project, so no source is removed;
a failed removal keeps the entry. After ``AUTOBOT_LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS`` failures an entry
is marked stuck, kept, counted, and raised as one pending approval per company (#17038); it is never dropped.
Approving it retries the listed removals (``code_source_removal_action``); rejecting it stands, and those
entries are not proposed again.

The source-store record is the source of truth for "is it gone": ``delete_source_and_cleanup`` returns False
both for a missing source and for a failed cleanup, so success is re-read from the store, not inferred.

This is its own outbox, not :mod:`llc.services.attachment_outbox`: that one removes files owned by one
node's mounted volume and keeps a stuck entry for a person with no approval; this one removes a shared
store record from any worker and files a per-company approval that can requeue it.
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
#: The post-approval action a proposal names; its executor is ``code_source_removal_action``.
ACTION = "llc.code_source_removal_retry"
#: Entries one proposal lists. An approval acts on the listed entries only, so none is decided unseen.
MAX_ENTRIES_PER_PROPOSAL = 20


def enqueue_source_removal(session: AsyncSession, project: Any, code_source_id: str) -> Entry:
    """Record the owed removal in the caller's transaction; it commits or rolls back with the project delete."""
    entry = Entry(
        id=uuid.uuid4(), project_id=project.id, company_id=project.company_id, code_source_id=str(code_source_id)
    )
    session.add(entry)
    return entry


def _claim_statement(only_ids: list[uuid.UUID] | None = None) -> sa.Select:
    """Entries due now (of *only_ids* when given), oldest attempt first, locked against a concurrent drain."""
    retry_before = now_utc() - timedelta(seconds=LLC_CODE_SOURCE_REMOVAL_RETRY_SECONDS)
    due = (
        sa.select(Entry)
        .where(Entry.stuck_at.is_(None), sa.or_(Entry.last_attempt_at.is_(None), Entry.last_attempt_at <= retry_before))
        .order_by(Entry.last_attempt_at.asc().nulls_first(), Entry.created_at)
        .limit(MAX_REMOVALS_PER_DRAIN)
        .with_for_update(skip_locked=True)
    )
    return due if only_ids is None else due.where(Entry.id.in_(only_ids))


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


async def drain_source_removals(session: AsyncSession, only_ids: list[uuid.UUID] | None = None) -> dict[str, int]:
    """Claim and attempt the due entries (only *only_ids* when given); returns ``{removed, failed, stuck}``.

    Commits. An entry another worker holds is not seen (SKIP LOCKED), so a lost race drains nothing.
    """
    entries = list((await session.execute(_claim_statement(only_ids))).scalars().all())
    removed = 0
    for entry in entries:
        removed += await _attempt(session, entry)
    await session.commit()
    stuck = await session.scalar(sa.select(sa.func.count()).select_from(Entry).where(Entry.stuck_at.is_not(None)))
    return {"removed": removed, "failed": len(entries) - removed, "stuck": int(stuck or 0)}


def _own_proposals(column: sa.ColumnElement, *statuses: ApprovalStatus) -> sa.Select:
    """*column* of this module's proposals in any of *statuses*."""
    return sa.select(column).where(
        Approval.requested_by_agent == PROPOSAL_REQUESTER,
        Approval.approval_type == ApprovalType.DESTRUCTIVE_ACTION.value,
        Approval.status.in_([status.value for status in statuses]),
    )


async def _companies_awaiting_review(session: AsyncSession) -> set:
    """Companies that already hold an undecided proposal from this module."""
    undecided = (ApprovalStatus.PENDING, ApprovalStatus.REVISION_REQUESTED)
    return set((await session.execute(_own_proposals(Approval.company_id, *undecided))).scalars().all())


async def _rejected_entry_ids(session: AsyncSession) -> set[str]:
    """Entries a person rejected a proposal for. The rejection stands: they are not proposed again (#17038)."""
    contexts = await session.execute(_own_proposals(Approval.context, ApprovalStatus.REJECTED))
    return {entry_id for context in contexts.scalars().all() for entry_id in (context or {}).get("removal_ids", [])}


def _proposal_payload(rows: list[Entry]) -> dict[str, Any]:
    listed = rows[:MAX_ENTRIES_PER_PROPOSAL]
    return {
        "kind": PROPOSAL_KIND,
        "action": ACTION,
        "summary": (
            f"{len(listed)} code source removal(s) could not be completed. Approve to retry them; "
            "reject to keep the sources and not be asked about them again."
        ),
        "count": len(listed),
        "removal_ids": [str(r.id) for r in listed],
        "removals": [
            {"project_id": str(r.project_id), "code_source_id": r.code_source_id, "error": r.last_error} for r in listed
        ],
        "proposed_at": datetime.now(timezone.utc).isoformat(),
    }


async def _proposable_by_company(session: AsyncSession) -> dict[Any, list[Entry]]:
    """Stuck entries no one has rejected, grouped by their company, oldest first."""
    stuck = sa.select(Entry).where(Entry.stuck_at.is_not(None)).order_by(Entry.created_at)
    rows = (await session.execute(stuck)).scalars().all()
    refused = await _rejected_entry_ids(session) if rows else set()
    by_company: dict[Any, list[Entry]] = {}
    for row in rows:
        if str(row.id) not in refused:
            by_company.setdefault(row.company_id, []).append(row)
    return by_company


async def propose_stuck(session: AsyncSession) -> list:
    """Raise one pending approval PER COMPANY naming only that company's stuck entries; delete nothing.

    Returns them unpublished. The caller commits, then calls ``ApprovalService().publish_requested`` on each.
    """
    by_company = await _proposable_by_company(session)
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
