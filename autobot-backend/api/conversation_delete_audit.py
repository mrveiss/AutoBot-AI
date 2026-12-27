# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An administrator's delete of any user's chat, between its two audit rows (#21988).

The system-admin override stays, so every use of it is on the tamper-evident trail: an ``attempted`` row is
committed before anything is removed (no row, no delete), and an outcome row linked to it follows. The rows
name the actor, the chat, its owner and the files removed, never what the chat said.
"""

import asyncio
from pathlib import Path
from typing import Any

from fastapi import Request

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


async def _record_outcome(attempt: AuditEvent, outcome: str, failure: str | None, files: list[str]) -> None:
    """Write the outcome row to its end even when the request is cancelled: the files are already gone."""
    write = record_control_outcome(attempt, outcome, failure, {"files_deleted": files})
    await asyncio.shield(fire_and_forget(write, name="chat delete outcome"))


async def audited_conversation_delete(
    request: Request, manager: Any, conversation_id: str
) -> tuple[list[str], list[str]]:
    """Delete the chat between its audit rows and return ``(files removed, errors)``; 503 when no row can be written."""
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
        files, errors = await _delete_files(manager, conversation_id)
    except (Exception, asyncio.CancelledError) as exc:
        await _record_outcome(attempt, ERROR, type(exc).__name__, [])
        raise
    failure = "files_remain" if errors else None if files else "not_found"
    await _record_outcome(attempt, FAILED if failure else SUCCESS, failure, files)
    return files, errors
