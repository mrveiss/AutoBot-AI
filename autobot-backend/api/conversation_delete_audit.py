# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An administrator's delete of any user's chat, between its two audit rows (#21988).

The system-admin override stays, so every use of it is on the tamper-evident trail: an ``attempted`` row is
committed before anything is removed (no row, no delete), and an outcome row linked to it follows. The chat's saved
memory goes inside the same two rows (#23894). They name the actor, the chat, its owner, the files removed and how
many memory rows went, never what the chat said.
"""

import asyncio
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

from api.chat_memory_cleanup import CHAT_KEPT, kept_chat_errors, memory_purged_for_delete, purge_memory_after_delete
from api.quarantine_read_audit import request_actor
from autobot_shared.async_compat import fire_and_forget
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


async def _owner_of(manager: Any, conversation_id: str) -> str | None:
    try:
        return await manager.get_session_owner(conversation_id)
    except SessionOwnerUnreadable:
        return OWNER_UNREADABLE


async def _delete_files(manager: Any, conversation_id: str) -> tuple[list[str], list[str]]:
    """``(files removed, errors)`` of the one locked delete.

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
    return [n for n in present if not validate_relative_path(n, chats_dir).exists()], errors


async def _delete_chat(manager: Any, conversation_id: str) -> tuple[list[str], list[str], dict]:
    """``(files removed, errors, what happened to the saved memory)``: memory first, under the session lease."""
    async with memory_purged_for_delete(manager, conversation_id) as memory_before:
        files, errors = await _delete_files(manager, conversation_id)
    errors += await kept_chat_errors(manager, conversation_id, memory_before)
    memory = await purge_memory_after_delete(conversation_id, memory_before)
    return files, errors, memory


async def _record_outcome(attempt: AuditEvent, outcome: str, failure: str | None, done: dict[str, Any]) -> None:
    """Write the outcome row to its end even when the request is cancelled: the files are already gone."""
    write = record_control_outcome(attempt, outcome, failure, done)
    await asyncio.shield(fire_and_forget(write, name="chat delete outcome"))


def _failure_of(exc: BaseException) -> str:
    """A fixed reason when the memory cleanup stopped the delete, else the exception's type; never its message."""
    if not isinstance(exc, HTTPException):
        return type(exc).__name__
    return "chat_kept_without_memory" if exc.detail == CHAT_KEPT else "memory_not_deleted"


async def audited_conversation_delete(
    request: Request, manager: Any, conversation_id: str
) -> tuple[list[str], list[str], dict]:
    """Delete the chat and its saved memory between the two audit rows; 503 when no row can be written.

    Returns ``(files removed, errors, memory cleanup)``; *errors* includes what the memory cleanup could not do.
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
    try:
        files, errors, memory = await _delete_chat(manager, conversation_id)
    except (Exception, asyncio.CancelledError) as exc:
        await _record_outcome(attempt, ERROR, _failure_of(exc), {"files_deleted": []})
        raise
    memory_errors = [error for key, error in memory.items() if key.endswith("_error") and error]
    failure = "files_remain" if errors else "memory_remains" if memory_errors else None if files else "not_found"
    done = {"files_deleted": files, "memory_cleanup": memory}
    await _record_outcome(attempt, FAILED if failure else SUCCESS, failure, done)
    return files, errors + memory_errors, memory
