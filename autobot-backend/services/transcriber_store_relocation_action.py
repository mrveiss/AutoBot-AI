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
from pathlib import Path
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from models.approval import ApprovalComment
from services.approval_execution import register_post_approval_action
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log
from services.transcriber_store_transfer import StoreRelocationRefused, destination_is_unused, is_staged, stage_store
from transcriber.upload_security import (
    LEGACY_TRANSCRIBER_DATA_SUBDIR,
    TRANSCRIBER_DB_NAME,
    store_location_overridden,
    transcriber_data_dir,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "transcriber_store_relocate"

#: ``context["kind"]``: a request to copy (the default, unnamed), a notice about data in two places, or a notice
#: about an emptied new store. Each is its own question, so a "no" to one does not silence another (#23764).
KIND_COPY, KIND_SPLIT, KIND_EMPTIED = "copy", "split", "emptied"

#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "transcriber.store_relocation_proposal"

#: What of a run's two records is already stored, while one is missing: (approval id, text) -> parts.
_stored: dict[tuple[str, str], set[str]] = {}
_retries: set[asyncio.Task] = set()
#: The first and the longest pause between attempts to complete a run's record, in seconds.
_RETRY_FIRST_SECONDS = 5.0
_RETRY_MAX_SECONDS = 300.0


def pending_relocation() -> tuple[Path, Path] | None:
    """``(old, new)`` when a pre-#23511 store exists, the new location holds no used store and no copy is staged.

    ``None`` when an explicit setting pins the store's location (nothing moved under the default), or a
    verified copy already waits for the next backend start.
    """
    if store_location_overridden():
        return None
    old = config.path.resolve(LEGACY_TRANSCRIBER_DATA_SUBDIR).resolve()
    new = transcriber_data_dir()
    if old == new or not (old / TRANSCRIBER_DB_NAME).is_file() or is_staged(new):
        return None
    return (old, new) if destination_is_unused(new) else None


def _context_matches(approval: "Approval", old: Path, new: Path) -> bool:
    ctx = approval.context or {}
    return ctx.get("old") == str(old) and ctx.get("new") == str(new)


def _plan_for(approval: "Approval") -> tuple[Path, Path]:
    """The paths to copy: re-derived from configuration, and refused when the approval names different ones."""
    if (approval.context or {}).get("kind", KIND_COPY) != KIND_COPY:
        raise StoreRelocationRefused("this request only reported data in two places; approving it copies nothing")
    plan = pending_relocation()
    if plan is None:
        raise StoreRelocationRefused(
            "there is no old transcriber store to relocate, the new one is already used, or a copy is already staged"
        )
    if not _context_matches(approval, *plan):
        raise StoreRelocationRefused("the approved paths no longer match the configured ones; propose again")
    return plan


async def record_without_approval(*, ok: bool, body: str) -> bool:
    """The audit entry of a run whose approval cannot be found, its only record (#17038); True once it is stored."""
    return await audit_log(
        AuditAction.TRANSCRIBER_STORE_RELOCATE.value,
        result="success" if ok else "failed",
        resource="transcriber_store",
        details={"approval_id": None, "outcome": body},
        durable=True,
    )


async def _make_usable_again(approval: "Approval", session: "AsyncSession") -> None:
    """End the failed transaction and load *approval* again: the dispatcher still reads it."""
    try:
        await session.rollback()
        await session.refresh(approval)
    except Exception:
        logger.exception("The session of a relocation approval could not be recovered")


async def _comment_stored(approval: "Approval", session: "AsyncSession", approval_id, body: str) -> bool:
    try:
        session.add(ApprovalComment(approval_id=approval_id, author="system", author_type="system", body=body))
        await session.commit()
    except Exception:
        logger.exception("Could not write the relocation comment on approval %s", approval_id)
        await _make_usable_again(approval, session)
        return False
    return True


async def record_on_approval(
    approval: "Approval", session: "AsyncSession", *, ok: bool, body: str, have: frozenset[str] = frozenset()
) -> bool:
    """The comment on the approval and the audit entry: every run owes both (#23526).

    True once both are stored. A later call for the same run writes only the one still missing; *have* names
    the parts (``comment``, ``audit``) found already stored.
    """
    approval_id, decided_by = approval.id, approval.decided_by_user  # a failed write leaves *approval* unreadable
    key = (str(approval_id), body)
    stored = _stored.setdefault(key, set())
    stored.update(have)
    if "comment" not in stored and await _comment_stored(approval, session, approval_id, body):
        stored.add("comment")
    if "audit" not in stored and await audit_log(
        AuditAction.TRANSCRIBER_STORE_RELOCATE.value,
        result="success" if ok else "failed",
        user_id=decided_by,
        resource="transcriber_store",
        details={"approval_id": str(approval_id), "outcome": body},
        durable=True,
    ):
        stored.add("audit")
    if len(stored) < 2:
        return False
    del _stored[key]
    return True


async def _record_until_stored(approval_id, *, ok: bool, body: str) -> None:
    """Try again, less and less often, for the part of a run's record that is missing."""
    from models.approval import Approval
    from user_management.database import get_async_session_factory

    pause = _RETRY_FIRST_SECONDS
    while True:
        await asyncio.sleep(pause)
        try:
            async with get_async_session_factory()() as session:
                approval = await session.get(Approval, approval_id)
                if approval is not None and await record_on_approval(approval, session, ok=ok, body=body):
                    return
        except Exception:
            logger.exception("The relocation record of approval %s is still incomplete", approval_id)
        pause = min(pause * 2, _RETRY_MAX_SECONDS)


def _record_later(approval_id, *, ok: bool, body: str) -> None:
    """Held in memory: a restart before it succeeds loses the retry, and the log says what is missing."""
    logger.error("The record of approval %s is incomplete and will be tried again: %s", approval_id, body)
    task = asyncio.create_task(_record_until_stored(approval_id, ok=ok, body=body), name="transcriber-run-record")
    _retries.add(task)
    task.add_done_callback(_retries.discard)


async def record_run_or_retry(
    approval: "Approval", session: "AsyncSession", *, ok: bool, body: str, have: frozenset[str] = frozenset()
) -> None:
    """:func:`record_on_approval`, with what could not be stored tried again while this process runs."""
    approval_id = approval.id  # read before a failed write can expire it
    if not await record_on_approval(approval, session, ok=ok, body=body, have=have):
        _record_later(approval_id, ok=ok, body=body)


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
    "execute_transcriber_store_relocate",
    "pending_relocation",
    "record_on_approval",
    "record_run_or_retry",
    "register_transcriber_store_relocation",
]
