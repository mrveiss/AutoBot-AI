# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What deleting a chat does with its files: delete them, or transfer them first (#24161).

A transfer runs before the chat is deleted: a file that stays behind after the delete cannot be reached
by anyone and still counts against the quota. So anything short of every file moved keeps the chat.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import HTTPException, Request

from api.conversation_files import _authorize_file_operation
from auth_middleware import check_admin_permission, resolve_human_user
from autobot_shared.logging_manager import get_logger
from chat_history.session_file import chat_is_stored
from chat_history.session_lease import session_lease

logger = get_logger(__name__)

_DESTINATIONS = {"transfer_kb": "kb", "transfer_shared": "shared"}
_KEPT = "The chat was not deleted"
FILES_KEPT_CODE = "chat_files_kept"
_FILES_KEPT = (
    f"{_KEPT} because some of its files could not be moved. Files already moved stay moved. "
    "If trying again does not help, choose another folder or another option."
)


async def _handle_conversation_files(request: Request, session_id: str, file_action: str) -> dict:
    """Delete the files of a deleted chat when that was asked for (#281)."""
    result = {"files_handled": False, "action_taken": file_action}
    files = getattr(request.app.state, "conversation_file_manager", None)
    if files is None:
        logger.warning("ConversationFileManager not available, skipping file handling for session %s", session_id)
        return result
    if file_action != "delete":
        return result
    try:
        deleted = await files.delete_session_files(session_id)
    except Exception as exc:
        logger.error("Error handling files for session %s (%s)", session_id, type(exc).__name__)
        return {**result, "error": "The files could not be deleted"}
    logger.info("Deleted %s files for session %s", deleted, session_id)
    return {"files_handled": True, "action_taken": file_action, "files_deleted": deleted}


async def _authorize_transfer(request: Request, session_id: str) -> None:
    """The transfer route's own rule: its router's admin gate, then the upload permission and strict ownership."""
    await check_admin_permission(request)
    await _authorize_file_operation(request, session_id, "upload")


async def _transfer(request: Request, files, session_id: str, destination: str, options: dict) -> tuple[int, dict]:
    """Move the files, then look again: how many went, and the names still in the chat (``_still_in_chat``)."""
    try:
        result = await files.transfer_session_files(
            session_id,
            destination,
            target_path=options.get("target_path"),
            tags=options.get("tags") or ["conversation_archive"],
            principal=await resolve_human_user(request),
        )
        left = _still_in_chat(result, await files.session_file_names(session_id))
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Could not transfer the files of session %s (%s)", session_id, type(exc).__name__)
        raise HTTPException(status_code=500, detail=f"{_KEPT}: its files could not be transferred.") from exc
    return result["total_transferred"], left


def _still_in_chat(result: dict, live: dict) -> dict:
    """Names apart: ``files`` were not moved, ``originals_kept`` are at the destination with the original left.

    *live*, read after the transfer, decides: a transferred file that is in it kept its original, and one that is
    not was moved, whatever was recorded. A live file the transfer never saw (added while it ran) was not moved.
    """
    failed, sent = result["failed_files"], result["transferred_files"]
    seen = {entry["file_id"] for entry in (*failed, *sent)}
    not_moved = [entry["filename"] for entry in failed]
    not_moved += [name for file_id, name in live.items() if file_id not in seen]
    return {"files": not_moved, "originals_kept": [e["filename"] for e in sent if e["file_id"] in live]}


async def _transfer_before_delete(
    request: Request, history, session_id: str, file_action: str, options: dict
) -> dict | None:
    """Move every file of a stored chat where *file_action* says; None when there is nothing to transfer."""
    destination = _DESTINATIONS.get(file_action)
    if destination is None or not await chat_is_stored(history, session_id):
        return None
    await _authorize_transfer(request, session_id)
    files = getattr(request.app.state, "conversation_file_manager", None)
    if files is None:
        raise HTTPException(status_code=503, detail=f"{_KEPT}: file management is not available.")
    transferred, left = await _transfer(request, files, session_id, destination, options)
    if any(left.values()):
        raise HTTPException(status_code=409, detail={"code": FILES_KEPT_CODE, "message": _FILES_KEPT, **left})
    return {"files_handled": True, "action_taken": file_action, "files_transferred": transferred, "files_failed": 0}


@asynccontextmanager
async def files_transferred_for_delete(
    request: Request, history, session_id: str, file_action: str, options: dict
) -> AsyncIterator[dict | None]:
    """Hold the session lease, transfer the files if asked, and let the body delete the chat.

    The lease is renewed while it is held and re-entrant in this task, so the delete in the body joins it, and a
    second delete waits and then finds no chat. Raises, so that the chat is kept, unless every file was moved.
    """
    async with session_lease(session_id, "delete_session"):
        yield await _transfer_before_delete(request, history, session_id, file_action, options)
