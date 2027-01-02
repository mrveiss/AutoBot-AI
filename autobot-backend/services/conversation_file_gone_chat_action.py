# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Asks a person before attachments whose chat is gone are removed, and removes the approved ones (#24033, #17038).

One request names up to ``_MAX_LISTED`` files; the rest follow in the next sweep. Nothing is removed before a yes: a
request nobody decides stays pending, and a file that was refused is not asked for again. The request, its refusal,
and the removal with its outcome each leave a durable audit entry.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

from autobot_shared.logging_manager import get_logger
from chat_history import ChatHistoryManager
from conversation_file_cleanup import BYTES_ABSENT, remove_approved_file
from conversation_file_gone_chat import (
    TRANSCRIPTS_MISSING,
    GoneChatFiles,
    gone_chat_files,
    look_for_run,
    mark_gone_chat_file,
)
from models.approval import ApprovalComment
from services.approval_execution import note_not_done, register_post_approval_action
from services.audit.outcome import FAILED, SUCCESS, record_control_attempt, record_control_outcome
from services.audit.taxonomy import AuditAction
from services.kb_approved_delete import no_proposal_while, require_approved, the_only_proposer
from services.kb_cleanup_proposals import (
    cleanup_proposal,
    propose_logged,
    record_cleanup_proposed,
    record_cleanup_refused,
    report_missing_outcome,
    require_context,
    standing_contexts,
)
from services.slm_stale_file_texts import human_size

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route to the executor below.
ACTION = "conversation_file_gone_chat_cleanup"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "services.conversation_file_gone_chat_action"
REQUESTED_BY = "service:conversation-file-gone-chat"
_SERVICE_USER = {"username": REQUESTED_BY, "role": "service", "service": True}
_RESOURCE = "conversation_files"
_MAX_LISTED = 200
_MAX_NAME = 120
#: How many kept files the comment on the request explains; the audit entry has them all.
_MAX_REASONS = 10
#: Why a file is listed as kept between its marking and the removal of its content, also when that stops halfway.
_CONTENT_LEFT = "marked as deleted; its content is not removed yet"
_UNFINISHED = "the run stopped at this file; it may be marked as deleted, its content is not removed"


def _line(item: dict[str, Any]) -> str:
    name = " ".join(item["name"].split())[:_MAX_NAME]
    return f"{name} ({human_size(item['size'])}, chat {item['session_id']})"


_NO_TRANSCRIPTS = (
    "The folder of older chat transcripts does not exist on this server. That is normal when it never had any. "
    "If it had, refuse this: the storage may be away, and files of those chats would be in this list.\n"
)


def _description(files: list[dict[str, Any]], waiting: int, found: GoneChatFiles) -> str:
    transcripts = _NO_TRANSCRIPTS if found.transcripts == TRANSCRIPTS_MISSING else ""
    more = f"\n{waiting} more are asked for after this request." if waiting else ""
    lines = "\n".join(f"- {_line(item)}" for item in files)
    return (
        "No chat file was found for the chats these files belong to. Most likely the chats were deleted and their "
        "files stayed; nobody can open or delete such files, and they still count against the space of the person "
        f"who uploaded them. Files are stored for {found.chats} chats, and {found.chats_found} of those chats were "
        "found. If chats are missing that should be there, refuse this and look at the chat folder first.\n"
        f"{transcripts}"
        "Approving removes exactly these files with their content, at once and for good, except one whose chat is "
        f"found by then or whose content was changed.\n\n{lines}{more}"
    )


async def _raise_request(db: "AsyncSession", fresh: list[dict[str, Any]], found: GoneChatFiles) -> str:
    """The durable audit row first (no row, no request), then the pending request it names."""
    from services.approval_gate_service import ApprovalGateService

    files = fresh[:_MAX_LISTED]
    approval_id = uuid.uuid4()
    await record_cleanup_proposed(
        approval_id,
        _SERVICE_USER,
        operation=AuditAction.CONVERSATION_FILE_GONE_CHAT_PROPOSED.value,
        resource=_RESOURCE,
    )
    size = human_size(sum(item["size"] for item in files))
    proposal = cleanup_proposal(
        _SERVICE_USER,
        title=f"Remove {len(files)} files without a chat ({size})",
        description=_description(files, len(fresh) - len(files), found),
        context={
            "action": ACTION,
            "files": {item["file_id"]: _line(item) for item in files},
            "hashes": {item["file_id"]: item["hash"] for item in files},
            "transcripts": found.transcripts,
        },
        approval_id=approval_id,
    )
    return str((await ApprovalGateService(db).create_approval(**proposal)).id)


async def propose_gone_chat_files(manager) -> str | None:
    """Raise a request for the left-behind files no request names yet; its id, or None when there are none."""
    if not (await gone_chat_files(manager, ChatHistoryManager)).files:
        return None
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as db:
        await the_only_proposer(db, ACTION)  # an approved request that is running holds this too
        found = await gone_chat_files(manager, ChatHistoryManager)  # again: a run that just ended has removed some
        standing = await standing_contexts(db, REQUESTED_BY, ACTION)
        named = {file_id for context in standing for file_id in context.get("files", {})}
        fresh = [item for item in found.files if item["file_id"] not in named]
        logger.info("%d attachments without a chat are stored, %d not asked for yet", len(found.files), len(fresh))
        return await _raise_request(db, fresh, found) if fresh else None


async def propose_gone_chat_files_logged(manager) -> None:
    """For a caller that must not fail on it: a failure is logged at error, the files stay."""
    await propose_logged(propose_gone_chat_files(manager), "the removal of files without a chat", "files")


async def _remove_each(
    hashes: dict[str, str | None], transcripts: str, removed: list[str], kept: dict[str, str]
) -> None:
    from conversation_file_manager import get_conversation_file_manager

    manager, chats = await get_conversation_file_manager(), await asyncio.to_thread(ChatHistoryManager)
    look = await look_for_run(chats, transcripts)
    for file_id, approved_hash in hashes.items():
        kept[file_id] = _UNFINISHED  # so that a run stopped while it marks still names the file
        if reason := await mark_gone_chat_file(manager, chats, look, file_id, approved_hash):
            kept[file_id] = reason
            continue
        kept[file_id] = _CONTENT_LEFT
        result = await remove_approved_file(manager, file_id, approved_hash)
        if result["removed"] or result["reason"] == BYTES_ABSENT:
            del kept[file_id]
            removed.append(file_id)
        else:  # it stays in the ordinary queue of deleted files
            kept[file_id] = f"{_CONTENT_LEFT}: {result['reason']}"


async def _remove_audited(
    approval: "Approval", session: "AsyncSession", hashes: dict[str, str | None], transcripts: str
) -> tuple[list[str], dict[str, str]]:
    """The ``attempted`` row, the removals, then the outcome with every file; no committed row, no removal (#22130)."""
    attempt = await record_control_attempt(
        AuditAction.CONVERSATION_FILE_GONE_CHAT_CLEANUP.value,
        user_id=approval.decided_by_user,
        resource=_RESOURCE,
        details={"approval_id": str(approval.id), "files": len(hashes)},
    )
    if attempt is None:
        raise RuntimeError(f"the audit entry for approval {approval.id} could not be written; nothing was removed")
    removed: list[str] = []
    kept: dict[str, str] = {}
    done = {"removed": removed, "kept": kept}
    try:
        await _remove_each(hashes, transcripts, removed, kept)
    except BaseException as exc:  # a removal that stopped halfway is an outcome too, with what went before it
        if not await record_control_outcome(attempt, FAILED, type(exc).__name__, done):
            await report_missing_outcome(approval, session, _RESOURCE)
        raise
    failure = "files_kept" if kept else None
    if not await record_control_outcome(attempt, FAILED if kept else SUCCESS, failure, done):
        await report_missing_outcome(approval, session, _RESOURCE)
    return removed, kept


async def execute_gone_chat_cleanup(approval: "Approval", session: "AsyncSession") -> None:
    """Remove the files an approved request named, except those a chat uses or that changed, and say so on it."""
    require_approved(approval, ACTION, "removing files without a chat")
    files, hashes, transcripts = require_context(approval, "files", "hashes", "transcripts")
    approved = {file_id: hashes[file_id] for file_id in files}
    async with no_proposal_while(ACTION):
        removed, kept = await _remove_audited(approval, session, approved, transcripts)
    body = f"{len(removed)} of {len(files)} files are removed."
    if kept:
        note_not_done(approval)
        reasons = [f"- {files[file_id]}: {reason}" for file_id, reason in list(kept.items())[:_MAX_REASONS]]
        body = "\n".join([f"{body} {len(kept)} stayed:", *reasons])
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


async def record_gone_chat_refusal(approval: "Approval", _session: "AsyncSession") -> None:
    """The durable audit entry of a request that ended without a yes; every file stays."""
    await record_cleanup_refused(
        approval, operation=AuditAction.CONVERSATION_FILE_GONE_CHAT_CLEANUP.value, resource=_RESOURCE
    )


def register_gone_chat_cleanup() -> None:
    """Idempotent; ``api.approval_gates`` calls it. Server-only and admin-decided: it deletes stored files."""
    register_post_approval_action(
        ACTION,
        execute_gone_chat_cleanup,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
        on_declined=record_gone_chat_refusal,
    )
