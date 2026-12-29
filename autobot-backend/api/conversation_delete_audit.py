# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An administrator's delete of any user's chat, between its two audit rows (#21988).

The system-admin override stays, so every use of it is on the tamper-evident trail: an ``attempted`` row is
committed before anything is removed (no row, no delete), and an outcome row linked to it follows. The chat's saved
memory goes inside the same two rows (#23894), and so do its attachments (#24033): they are marked as deleted, as by
a user's own delete, and their content waits for an approval (#17038, #20234). The rows name the actor, the chat, its
owner, the files removed and how many attachments and memory rows went, never what the chat said.
``attachments_deleted`` counts the files taken from this chat, including one that stays because another chat uses it.
Empty, it says that the attachments were not marked; deleting the chat again marks them.
"""

import asyncio
from pathlib import Path
from typing import Any

from fastapi import Request

from api.chat_memory_cleanup import (
    CHAT_KEPT,
    MemoryCleanupRefused,
    empty_cleanup,
    kept_chat_errors,
    memory_purged_for_delete,
    outcome_unknown,
    purge_memory_after_delete,
)
from api.quarantine_read_audit import request_actor
from autobot_shared.async_compat import finish_through_cancel, fire_and_forget
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.path_validator import validate_relative_path
from chat_history.session_lease import SessionLeaseError
from security.session_owner_errors import SessionOwnerUnreadable
from services.audit.outcome import (
    ERROR,
    FAILED,
    SUCCESS,
    attempt_unrecorded,
    record_control_attempt,
    record_control_outcome,
)
from services.audit.taxonomy import AuditAction, AuditEvent

logger = get_logger(__name__)

#: What delete_session removes besides the legacy ``chat_<id>.json``: each one found gone is reported.
_SESSION_FILE_SUFFIXES = ("_chat.json", "_terminal_transcript.txt", "_terminal.log")
#: Recorded as the owner of a chat whose file cannot be read; an admin may still remove it.
OWNER_UNREADABLE = "unreadable"
#: The error of a delete whose chat is gone while its attachments are not marked; deleting it again marks them.
ATTACHMENTS_REMAIN = "The files attached to the chat could not be deleted; delete the chat again to retry"


async def _owner_of(manager: Any, conversation_id: str) -> str | None:
    try:
        return await manager.get_session_owner(conversation_id)
    except SessionOwnerUnreadable:
        return OWNER_UNREADABLE


async def _delete_files(manager: Any, conversation_id: str, done: dict[str, Any]) -> list[str]:
    """The errors of the one locked delete; the files it removed go to *done*, also when it raises or is cancelled.

    #20862: the session files go through delete_session, which takes the session lease and is fenced like a
    save, so a delete cannot race a write and be undone by it.
    """
    chats_dir = Path(manager.chats_directory())  # the directory delete_session itself works on
    names = [f"{conversation_id}{suffix}" for suffix in _SESSION_FILE_SUFFIXES] + [f"chat_{conversation_id}.json"]
    present = [n for n in names if validate_relative_path(n, chats_dir).exists()]
    errors: list[str] = []
    try:
        deleted = await manager.delete_session(conversation_id)
        if not deleted and any(validate_relative_path(n, chats_dir).exists() for n in present):
            errors.append("Error deleting chat file")  # the manager refused and a file is still there
    except SessionLeaseError:
        raise  # answered by the app-wide handler (initialization/session_lease_handlers.py)
    except Exception:
        logger.exception("Unexpected error deleting conversation files")
        errors.append("Error deleting chat file")
    finally:
        done["files_deleted"] = [n for n in present if not validate_relative_path(n, chats_dir).exists()]
    return errors


async def _mark_attachments(request: Request, conversation_id: str, done: dict[str, Any]) -> list[str]:
    """Mark the chat's attachments as deleted; the error when that failed."""
    attachments = getattr(request.app.state, "conversation_file_manager", None)

    async def mark() -> None:  # sets the count itself, so that a cancel cannot come between the two
        if attachments is None:
            raise RuntimeError("no conversation file manager")
        done["attachments_deleted"] = await attachments.delete_session_files(conversation_id)

    try:
        await finish_through_cancel(mark(), name="chat attachments")
    except Exception:
        logger.exception("The attachments of a deleted chat could not be marked as deleted")
        return [ATTACHMENTS_REMAIN]
    return []


async def _delete_chat(request: Request, manager: Any, conversation_id: str, done: dict[str, Any]) -> list[str]:
    """Memory first, then the files, then the attachments, all under the session lease; returns the errors.

    The lease keeps the chat from being created again before its attachments are marked, or those of the new one
    would go too. A chat that stays keeps its attachments.

    *done* is filled step by step, so the outcome row of a delete that stops halfway holds what was removed.
    """
    done["memory_cleanup"] = progress = empty_cleanup()
    async with memory_purged_for_delete(manager, conversation_id, progress) as memory_before:
        errors = await _delete_files(manager, conversation_id, done)
        errors += await kept_chat_errors(manager, conversation_id, memory_before)
        errors = errors or await _mark_attachments(request, conversation_id, done)
    done["memory_cleanup"] = await purge_memory_after_delete(conversation_id, memory_before)
    return errors


async def _record_outcome(attempt: AuditEvent, outcome: str, failure: str | None, done: dict[str, Any]) -> None:
    """Write the outcome row to its end even when the request is cancelled: the files are already gone."""
    write = record_control_outcome(attempt, outcome, failure, done)
    await asyncio.shield(fire_and_forget(write, name="chat delete outcome"))


async def _record_stopped(attempt: AuditEvent, exc: BaseException, done: dict[str, Any]) -> None:
    """The outcome of a delete that raised or was cancelled: a fixed reason or the type, never the message."""
    failure = type(exc).__name__
    if isinstance(exc, MemoryCleanupRefused):
        not_deleted = "memory_outcome_unknown" if outcome_unknown(exc.cleanup) else "memory_not_deleted"
        failure = "chat_kept_without_memory" if exc.detail == CHAT_KEPT else not_deleted
        done["memory_cleanup"] = exc.cleanup  # one store may have been cleared before the other failed
    await _record_outcome(attempt, ERROR, failure, done)


async def audited_conversation_delete(
    request: Request, manager: Any, conversation_id: str
) -> tuple[list[str], list[str], dict, int]:
    """Delete the chat, its memory and its attachments between the two audit rows; 503 when no row can be written.

    Returns ``(files removed, errors, memory cleanup, attachments marked)``; *errors* includes what the memory
    cleanup could not do. An attachment is marked also when the chat itself is gone already.
    """
    client = getattr(request, "client", None)
    attempt = await record_control_attempt(
        AuditAction.SESSION_DELETE.value,
        user_id=await request_actor(request),
        ip_address=client.host if client else None,
        session_id=conversation_id,
        resource=conversation_id,
        resource_type="chat_session",
        details={"owner": await _owner_of(manager, conversation_id), "by": "admin_override"},
    )
    if attempt is None:
        raise attempt_unrecorded()
    done: dict[str, Any] = {"files_deleted": [], "attachments_deleted": None}
    try:
        errors = await _delete_chat(request, manager, conversation_id, done)
    except (Exception, asyncio.CancelledError) as exc:
        await _record_stopped(attempt, exc, done)
        raise
    files, memory = done["files_deleted"], done["memory_cleanup"]
    memory_errors = [error for key, error in memory.items() if key.endswith("_error") and error]
    remains = "memory_outcome_unknown" if outcome_unknown(memory) else "memory_remains"
    kept = "attachments_remain" if ATTACHMENTS_REMAIN in errors else "files_remain"
    found = files or done["attachments_deleted"]
    failure = kept if errors else remains if memory_errors else None if found else "not_found"
    await _record_outcome(attempt, FAILED if failure else SUCCESS, failure, done)
    return files, errors + memory_errors, memory, done["attachments_deleted"] or 0
