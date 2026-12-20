# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Copies an existing transcriber store into ``AUTOBOT_DATA_DIR``, only behind an approved request (#23526, #17038).

#23511 moved the transcriber store's default under the configured data dir. A host whose store sits at the old
``<base_dir>/data/transcriber`` keeps it there until a human approves its relocation. The proposal
(``transcriber/store_relocation_proposal.py``) is an ordinary approval-gate request,
``approval_type=destructive_action``, whose context names this action and both paths::

    {"action": "transcriber_store_relocate", "old": "...", "new": "..."}

Approving it runs :func:`execute_transcriber_store_relocate`: COPY the store (database with its ``-wal`` and
``-shm`` files, uploads), check the copy, rewrite each recording's absolute ``filepath`` to the new prefix, and
leave the old store in place -- deleting it is a separate approved gate. The paths are re-derived from
configuration, never trusted from the context. Every run, refused or not, leaves a comment on the approval and
an audit entry (#17038 rule 3). The running backend keeps its open database until it restarts.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from autobot_shared.ssot_config import config
from models.approval import ApprovalComment
from services.approval_execution import register_post_approval_action
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log
from services.transcriber_store_transfer import StoreRelocationRefused, copy_store, destination_is_unused
from transcriber.upload_security import LEGACY_TRANSCRIBER_DATA_SUBDIR, TRANSCRIBER_DB_NAME, transcriber_data_dir

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "transcriber_store_relocate"

#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "transcriber.store_relocation_proposal"


def pending_relocation() -> tuple[Path, Path] | None:
    """``(old, new)`` when a pre-#23511 store exists and the new location holds no used store; else ``None``."""
    if os.getenv("TRANSCRIBER_DATA_DIR"):
        return None  # an explicit directory was chosen; nothing moved under it
    old = config.path.resolve(LEGACY_TRANSCRIBER_DATA_SUBDIR).resolve()
    new = transcriber_data_dir()
    if old == new or not (old / TRANSCRIBER_DB_NAME).is_file() or not destination_is_unused(new):
        return None
    return old, new


def _context_matches(approval: "Approval", old: Path, new: Path) -> bool:
    ctx = approval.context or {}
    return ctx.get("old") == str(old) and ctx.get("new") == str(new)


def _plan_for(approval: "Approval") -> tuple[Path, Path]:
    """The paths to copy: re-derived from configuration, and refused when the approval names different ones."""
    plan = pending_relocation()
    if plan is None:
        raise StoreRelocationRefused("there is no old transcriber store to relocate, or the new one is already used")
    if not _context_matches(approval, *plan):
        raise StoreRelocationRefused("the approved paths no longer match the configured ones; propose again")
    return plan


async def _record(approval: "Approval", session: "AsyncSession", *, ok: bool, body: str) -> None:
    """The comment on the approval and the audit entry, written for every run."""
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()
    await audit_log(
        AuditAction.TRANSCRIBER_STORE_RELOCATE.value,
        result="success" if ok else "failed",
        user_id=approval.decided_by_user,
        resource="transcriber_store",
        details={"approval_id": str(approval.id), "outcome": body},
    )


async def execute_transcriber_store_relocate(approval: "Approval", session: "AsyncSession") -> None:
    """Copy the store an approved gate named, rewrite its recording paths, and record what happened."""
    try:
        old, new = _plan_for(approval)
        outcome = await asyncio.to_thread(copy_store, old, new)
    except (StoreRelocationRefused, OSError, sqlite3.Error) as exc:
        await _record(approval, session, ok=False, body=f"Transcriber store relocation did NOT run: {exc}")
        raise  # #17141: the dispatcher records the failure durably too
    body = (
        f"Copied {outcome.files_copied} files of the transcriber store to the data directory and rewrote "
        f"{outcome.recordings_rewritten} recording paths. The old store is untouched; restart the backend."
    )
    await _record(approval, session, ok=True, body=body)


def register_transcriber_store_relocation() -> None:
    """Idempotent: re-registering replaces the same key with an equal handler."""
    register_post_approval_action(
        ACTION, execute_transcriber_store_relocate, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = [
    "ACTION",
    "PROPOSED_BY",
    "execute_transcriber_store_relocate",
    "pending_relocation",
    "register_transcriber_store_relocation",
]
