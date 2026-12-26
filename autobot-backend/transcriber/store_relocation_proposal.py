# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes, once at startup, copying an existing transcriber store into the data dir (#23526, #17038).

``upload_security._warn_if_legacy_store_unmoved`` only logs. This raises the ``destructive_action`` approval a
human decides on; nothing is copied here. Idempotent: a pending proposal is reused, never duplicated (a partial
unique index makes the second of two racing workers' inserts fail, and it returns the winner), and a
rejected one is never raised again for the same pair.
Importing the module registers the handler, so it is in place before any approval can reach it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError

from autobot_shared.logging_manager import get_logger
from services.audit.taxonomy import AuditAction
from services.audit_logger import get_audit_logger
from services.transcriber_store_relocation_action import (
    ACTION,
    KIND_COPY,
    KIND_EMPTIED,
    KIND_SPLIT,
    pending_relocation,
    record_on_approval,
    record_run_or_retry,
    record_without_approval,
    register_transcriber_store_relocation,
)
from services.transcriber_store_transfer import STAGED_MARKER, is_staged
from transcriber.upload_security import emptied_beside_old, legacy_data_dir, split_stores, transcriber_data_dir

logger = get_logger(__name__)

register_transcriber_store_relocation()


async def _prior_proposal(db, old: Path, new: Path, kind: str) -> tuple[str, str] | None:
    """``(id, status)`` of a proposal for this old/new pair that is pending, or that a human answered.

    Approving the notice about data in two places answers it as well: it asks for nothing else. A "no" is not
    re-asked, but only for the same *kind*: refusing the copy says nothing about data now in both places. A
    pending one of either kind is reused, since the unique index allows one per pair.
    """
    from models.approval import Approval, ApprovalStatus

    answered = [ApprovalStatus.REJECTED.value]
    if kind != KIND_COPY:
        answered.append(ApprovalStatus.APPROVED.value)
    query = select(Approval.id, Approval.status).where(
        or_(
            Approval.status == ApprovalStatus.PENDING.value,
            and_(
                Approval.status.in_(answered),
                func.coalesce(Approval.context["kind"].astext, KIND_COPY) == kind,  # a copy request names no kind
            ),
        ),
        Approval.context["action"].astext == ACTION,
        Approval.context["old"].astext == str(old),
        Approval.context["new"].astext == str(new),
    )
    pending_first = query.order_by(Approval.status != ApprovalStatus.PENDING.value)
    found = (await db.execute(pending_first)).first()
    return (str(found[0]), str(found[1])) if found else None


_COPY_TEXT = (
    "Copy the transcriber store into the data directory",
    "The transcriber store default moved under the data directory (#23511). Approving COPIES the old "
    "store, verified, beside the new location and rewrites the recording paths; the copy takes effect "
    "at the next backend start, only while the new location is still unused. The old store stays in place "
    "and stays in use until then.",
)
_SPLIT_TEXT = (
    "Transcriber data exists in two places",
    "Both the old and the new transcriber store hold projects or recordings. The new one is in use; the old "
    "one is not read. Nothing is merged or deleted. Approving changes nothing and records a refusal: decide "
    "which store to keep, resolve the two directories by hand, then reject this request (#23459).",
)


_EMPTIED_TEXT = (
    "An emptied transcriber store lies beside the one in use",
    "The new transcriber store was used and holds no project or recording now; the old one holds data and is in "
    "use. Nothing is merged or deleted, and the old data is not copied over the new directory. Approving changes "
    "nothing and records a refusal: clear or keep the new directory by hand, then reject this request (#23764).",
)


async def _approved_proposal(db):
    """The newest approved request to copy between the configured stores: the one whose staged copy is refreshed."""
    from models.approval import Approval, ApprovalStatus

    query = (
        select(Approval)
        .where(
            Approval.status == ApprovalStatus.APPROVED.value,
            Approval.context["action"].astext == ACTION,
            func.coalesce(Approval.context["kind"].astext, KIND_COPY) == KIND_COPY,
            Approval.context["old"].astext == str(legacy_data_dir()),
            Approval.context["new"].astext == str(transcriber_data_dir()),
        )
        .order_by(Approval.created_at.desc())
    )
    return (await db.execute(query)).scalars().first()


async def record_recopy(*, ok: bool, body: str) -> None:
    """Comment and audit entry on the approval for the copy taken again at startup (#23459).

    When the configured paths have changed since the approval, none matches: the audit entry is made without one.
    Raises ``RuntimeError`` when nothing could be stored, so that the caller keeps the outcome and tries again.
    """
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as db:
        approval = await _approved_proposal(db)
        if approval is None:
            logger.error("No approved relocation request to record the startup copy on: %s", body)
            recorded = await record_without_approval(ok=ok, body=body)
        else:
            recorded = await record_on_approval(approval, db, ok=ok, body=body)
    if not recorded:
        raise RuntimeError("neither the approval nor the audit log took the record")


#: How the comment of a successful run begins; the action writes it.
_STAGED_WORD = "Staged"
#: How many audit rows one read of the trail asks for.
_AUDIT_PAGE = 1000


async def _success_audited(approval_id) -> bool:
    """Whether the audit trail holds the staging run of this approval. Raises when it cannot be read.

    A later startup copy is recorded against the same approval, so the outcome's own words are matched.
    """
    trail = await get_audit_logger()
    offset = 0
    while True:  # newest first: a row written meanwhile repeats one on the next page, and hides none
        entries = await trail.query(
            start_time=datetime.fromtimestamp(0, tz=timezone.utc),
            limit=_AUDIT_PAGE,
            offset=offset,
            operation=AuditAction.TRANSCRIBER_STORE_RELOCATE.value,
            result="success",
        )
        if any(
            (entry.details or {}).get("approval_id") == str(approval_id)
            and str((entry.details or {}).get("outcome") or "").startswith(_STAGED_WORD)
            for entry in entries
        ):
            return True
        if len(entries) < _AUDIT_PAGE:
            return False
        offset += len(entries)


async def recover_run_record() -> None:
    """Write again the parts of a run's record that a restart lost: the comment, the audit row (#23526).

    What is stored says it ran: the verified copy, staged or already in place, beside an approved request. A
    failed run leaves nothing on disk; the approval dispatcher records that one. When the audit trail cannot be
    read, nothing is written and the next start tries again.
    """
    from models.approval import ApprovalComment
    from user_management.database import get_async_session_factory

    new = transcriber_data_dir()
    if not (is_staged(new) or (new / STAGED_MARKER).is_file()):
        return
    async with get_async_session_factory()() as db:
        approval = await _approved_proposal(db)
        if approval is None:
            return
        query = select(ApprovalComment.id).where(
            ApprovalComment.approval_id == approval.id, ApprovalComment.body.startswith(_STAGED_WORD)
        )
        have = {"comment"} if (await db.execute(query)).first() is not None else set()
        if await _success_audited(approval.id):
            have.add("audit")
        if len(have) < 2:
            body = f"{_STAGED_WORD} a verified copy of the store; this record was written again after a restart."
            await record_run_or_retry(approval, db, ok=True, body=body, have=frozenset(have))


async def _create_proposal(db, old: Path, new: Path, kind: str, text: tuple[str, str]) -> str:
    from models.approval import ApprovalType
    from services.approval_gate_service import ApprovalGateService

    approval = await ApprovalGateService(db).create_approval(
        title=text[0],
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        description=text[1],
        context={"action": ACTION, "old": str(old), "new": str(new), **({} if kind == KIND_COPY else {"kind": kind})},
    )
    return str(approval.id)


async def propose_store_relocation() -> str | None:
    """Raise (or reuse the pending) proposal when an old store awaits relocation; ``None`` when none does.

    Also ``None`` when a human already rejected this pair. A relocation that succeeded leaves a used store at
    the destination, so :func:`pending_relocation` is already ``None`` and nothing is proposed.
    """
    plan, kind, text = pending_relocation(), KIND_COPY, _COPY_TEXT
    if plan is None:
        plan, kind, text = split_stores(), KIND_SPLIT, _SPLIT_TEXT
    if plan is None:
        plan, kind, text = emptied_beside_old(), KIND_EMPTIED, _EMPTIED_TEXT  # a notice: approving does nothing
    if plan is None:
        return None
    from models.approval import ApprovalStatus
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as db:
        if prior := await _prior_proposal(db, *plan, kind):
            gate_id, status = prior
            return gate_id if status == ApprovalStatus.PENDING.value else None
        try:
            gate_id = await _create_proposal(db, *plan, kind, text)
        except IntegrityError:
            await db.rollback()  # uq_approvals_pending_transcriber_store_relocate: another worker's proposal won
            winner = await _prior_proposal(db, *plan, kind)
            if winner is None:
                raise  # nothing won the index, so this is not that race: the error is real
            return winner[0] if winner[1] == ApprovalStatus.PENDING.value else None
    logger.warning("Proposed relocation of the transcriber store (approval %s, #23526)", gate_id)
    return gate_id
