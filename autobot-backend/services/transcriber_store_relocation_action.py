# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stages a copy of an existing transcriber store for the data dir, only behind an approved request (#23526, #17038).

#23511 moved the transcriber store's default under the configured data dir. A host whose store sits at the old
``<base_dir>/data/transcriber`` keeps it there until a human approves its relocation. The proposal
(``transcriber/store_relocation_proposal.py``) is an ordinary approval-gate request,
``approval_type=destructive_action``, whose context names this action and both paths::

    {"action": "transcriber_store_relocate", "old": "...", "new": "..."}

Approving it runs :func:`execute_transcriber_store_relocate`, which only STAGES: it COPIES the store (the database
through the sqlite backup API, the uploads file by file) into ``<new>.relocating``, checks the copy, rewrites each
recording's absolute ``filepath`` to the new prefix, and leaves the old store in place -- deleting it is a
separate approved gate. Nothing is swapped in the running process, which holds the destination's database open;
the staged copy takes the destination's place at the NEXT backend start (``transcriber/store_startup.py``), and
only while the destination is still unused. The paths are re-derived from configuration, never trusted from the
context. Every run, refused or not, leaves a comment on the approval and an audit entry (#17038 rule 3).
"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from models.approval import Approval, ApprovalComment
from services.approval_execution import register_post_approval_action
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log, get_audit_logger
from services.transcriber_owed_records import (
    CLAIMED,
    GONE,
    OwedRecord,
    claimed_owed_record,
    comment_id,
    first_attempt,
    forget_owed_record,
    new_run_id,
    save_owed_record,
)
from services.transcriber_store_transfer import StoreRelocationRefused, destination_is_unused, is_staged, stage_store
from transcriber.upload_security import (
    LEGACY_TRANSCRIBER_DATA_SUBDIR,
    TRANSCRIBER_DB_NAME,
    store_location_overridden,
    transcriber_data_dir,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "transcriber_store_relocate"

#: ``context["kind"]``: a request to copy (the default, unnamed), a notice about data in two places, or a notice
#: about an emptied new store. Each is its own question, so a "no" to one does not silence another (#23764).
KIND_COPY, KIND_SPLIT, KIND_EMPTIED = "copy", "split", "emptied"

#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "transcriber.store_relocation_proposal"

_retries: set[asyncio.Task] = set()
#: The first and the longest pause between attempts to complete a run's record, in seconds.
_RETRY_FIRST_SECONDS = 5.0
_RETRY_MAX_SECONDS = 300.0
#: How many audit rows one read of the trail asks for.
_AUDIT_PAGE = 1000


def _relocation_state() -> tuple[str | None, tuple[Path, Path] | None]:
    """``(code, (old, new))``: the one reason no store can be relocated now, or the paths to copy."""
    if store_location_overridden():
        return "location_set", None
    old = config.path.resolve(LEGACY_TRANSCRIBER_DATA_SUBDIR).resolve()
    new = transcriber_data_dir()
    if old == new or not (old / TRANSCRIBER_DB_NAME).is_file():
        return "no_old_store", None
    if is_staged(new):
        return "copy_already_staged", None
    return (None, (old, new)) if destination_is_unused(new) else ("new_store_used", None)


def pending_relocation() -> tuple[Path, Path] | None:
    """``(old, new)`` when a pre-#23511 store exists, the new location holds no used store and no copy is staged.

    ``None`` when an explicit setting pins the store's location (nothing moved under the default), or a
    verified copy already waits for the next backend start.
    """
    return _relocation_state()[1]


def _context_matches(approval: "Approval", old: Path, new: Path) -> bool:
    ctx = approval.context or {}
    return ctx.get("old") == str(old) and ctx.get("new") == str(new)


_REFUSALS = {
    "notice_only": "this request only reported data in two places; approving it copies nothing",
    "location_set": "a setting fixes where the transcriber store is, so nothing is relocated",
    "no_old_store": "there is no old transcriber store to relocate",
    "copy_already_staged": "a copy is already staged",
    "new_store_used": "the new transcriber store is already used",
    "paths_changed": "the approved paths no longer match the configured ones; propose again",
}


def relocation_block(approval: "Approval") -> tuple[str | None, tuple[Path, Path] | None]:
    """``(code, plan)`` for this request, by the handler's own rules; reads only (#24664)."""
    if (approval.context or {}).get("kind", KIND_COPY) != KIND_COPY:
        return "notice_only", None
    code, plan = _relocation_state()
    if code is None and not _context_matches(approval, *plan):
        return "paths_changed", None
    return code, plan


def _plan_for(approval: "Approval") -> tuple[Path, Path]:
    """The paths to copy: re-derived from configuration, and refused when the approval names different ones."""
    code, plan = relocation_block(approval)
    if code:
        raise StoreRelocationRefused(_REFUSALS[code])
    return plan


async def audit_holds(result: str, matches: Callable[[dict], bool]) -> bool:
    """Whether the audit trail holds a relocation row whose details *matches*. Raises when it cannot be read."""
    trail = await get_audit_logger()
    offset = 0
    while True:  # newest first: a row written meanwhile repeats one on the next page, and hides none
        entries = await trail.query(
            start_time=datetime.fromtimestamp(0, tz=timezone.utc),
            limit=_AUDIT_PAGE,
            offset=offset,
            operation=AuditAction.TRANSCRIBER_STORE_RELOCATE.value,
            result=result,
        )
        if any(matches(entry.details or {}) for entry in entries):
            return True
        if len(entries) < _AUDIT_PAGE:
            return False
        offset += len(entries)


async def _make_usable_again(approval: "Approval", session: "AsyncSession") -> None:
    """End the failed transaction and load *approval* again: the dispatcher still reads it."""
    try:
        await session.rollback()
        await session.refresh(approval)
    except Exception:
        logger.exception("The session of a relocation approval could not be recovered")


async def _comment_stored(approval: "Approval", session: "AsyncSession", approval_id, record: OwedRecord) -> bool:
    try:
        comment = ApprovalComment(
            id=comment_id(record), approval_id=approval_id, author="system", author_type="system", body=record.body
        )
        session.add(comment)
        await session.commit()
    except Exception:
        logger.exception("Could not write the relocation comment on approval %s", approval_id)
        await _make_usable_again(approval, session)
        return False
    return True


async def _stored_parts(session: "AsyncSession", approval, record: OwedRecord) -> set[str]:
    """What of *record* the database and the audit trail already hold."""
    found = set()
    if approval is not None and await session.get(ApprovalComment, comment_id(record)) is not None:
        found.add("comment")
    result = "success" if record.ok else "failed"
    if await audit_holds(result, lambda details: details.get("run_id") == record.run_id):
        found.add("audit")
    return found


async def record_on_approval(approval: "Approval | None", session: "AsyncSession", record: OwedRecord) -> bool:
    """The one writer of a run's comment and audit entry (#23526); True once nothing of *record* is left to write.

    It writes only under the record's claim, and after the first attempt only what is not already stored. Without
    an *approval* the audit entry is the only record (#17038).
    """
    with claimed_owed_record(record) as claim:
        if claim != CLAIMED:
            return claim == GONE
        # read now: a failed write leaves *approval* unreadable
        approval_id, decided_by = (approval.id, approval.decided_by_user) if approval else (None, None)
        have = set(record.have)
        if not first_attempt(record) or record.rebuilt:
            have |= await _stored_parts(session, approval, record)
        if approval is not None and "comment" not in have:
            if await _comment_stored(approval, session, approval_id, record):
                have.add("comment")
        if "audit" not in have and await audit_log(
            AuditAction.TRANSCRIBER_STORE_RELOCATE.value,
            result="success" if record.ok else "failed",
            user_id=decided_by,
            resource="transcriber_store",
            details={
                "approval_id": str(approval_id) if approval else None,
                "outcome": record.body,
                "run_id": record.run_id,
            },
            durable=True,
        ):
            have.add("audit")
        if "audit" not in have or (approval is not None and "comment" not in have):
            return False
        forget_owed_record(record)
    return True


async def load_approval(session: "AsyncSession", approval_id: str | None) -> "Approval | None":
    """The approval a record names; None when it names none, or not by a valid id, never a guess."""
    try:
        ident = uuid.UUID(approval_id or "")
    except ValueError:
        return None
    return await session.get(Approval, ident)


async def _record_until_stored(record: OwedRecord) -> None:
    """Try again, less and less often, for the part of a run's record that is missing."""
    from user_management.database import get_async_session_factory

    pause = _RETRY_FIRST_SECONDS
    while True:
        await asyncio.sleep(pause)
        try:
            async with get_async_session_factory()() as session:
                if await record_on_approval(await load_approval(session, record.approval_id), session, record):
                    return
        except Exception:
            logger.exception("The relocation record of approval %s is still incomplete", record.approval_id)
        pause = min(pause * 2, _RETRY_MAX_SECONDS)


def _record_later(record: OwedRecord) -> None:
    """Tried again while this process runs; after a restart, from what is kept on disk."""
    logger.error("The record of approval %s is incomplete and will be tried again: %s", record.approval_id, record.body)
    task = asyncio.create_task(_record_until_stored(record), name="transcriber-run-record")
    _retries.add(task)
    task.add_done_callback(_retries.discard)


async def complete_or_retry(approval: "Approval | None", session: "AsyncSession", record: OwedRecord) -> None:
    """:func:`record_on_approval`, with what could not be stored tried again while this process runs."""
    try:
        done = await record_on_approval(approval, session, record)
    except Exception as exc:
        logger.warning("A relocation record was not completed: %s", type(exc).__name__)
        done = False
    if not done:
        _record_later(record)


async def record_run_or_retry(
    approval: "Approval",
    session: "AsyncSession",
    *,
    ok: bool,
    body: str,
    have: frozenset[str] = frozenset(),
    run_id: str | None = None,
) -> None:
    """Keep what a run owes on disk, then write it. A *run_id* names a record rebuilt after a restart."""
    record = OwedRecord(
        run_id or new_run_id(), str(approval.id), ok, body, tuple(sorted(have)), rebuilt=run_id is not None
    )
    await asyncio.to_thread(save_owed_record, record)  # until both are stored, a restart has it
    await complete_or_retry(approval, session, record)


async def execute_transcriber_store_relocate(approval: "Approval", session: "AsyncSession") -> None:
    """Stage the store an approved gate named (verified, paths rewritten) and record what happened."""
    try:
        old, new = _plan_for(approval)
        outcome = await asyncio.to_thread(stage_store, old, new, str(approval.id))
    except Exception as exc:  # any failure is recorded, then re-raised for the dispatcher
        reason = exc if isinstance(exc, (StoreRelocationRefused, OSError, sqlite3.Error)) else type(exc).__name__
        await record_run_or_retry(
            approval, session, ok=False, body=f"Transcriber store relocation did NOT run: {reason}"
        )
        raise  # #17141: the dispatcher records the failure durably too
    body = (
        f"Staged {outcome.files_copied} files of the transcriber store and rewrote {outcome.recordings_rewritten} "
        "recording paths; the copy is verified. It takes effect at the next backend start, and only while the new "
        "location is still unused. The old store is untouched."
    )
    await record_run_or_retry(approval, session, ok=True, body=body)


def register_transcriber_store_relocation() -> None:
    """Idempotent: re-registering replaces the same key with an equal handler."""
    register_post_approval_action(
        ACTION, execute_transcriber_store_relocate, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = [
    "ACTION",
    "KIND_COPY",
    "KIND_SPLIT",
    "PROPOSED_BY",
    "audit_holds",
    "complete_or_retry",
    "execute_transcriber_store_relocate",
    "load_approval",
    "pending_relocation",
    "record_on_approval",
    "record_run_or_retry",
    "register_transcriber_store_relocation",
]
