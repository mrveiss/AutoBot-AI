# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting a chat deletes its saved memory: verbatim turns and past questions (#23894).

The memory goes BEFORE the chat. A store that cannot be cleared keeps the chat, so the
user can delete it again; once the chat is gone nothing could prove who may retry.
A second pass after the delete takes what an in-flight turn saved in between; later
writes are refused by the delete tombstone (``chat_was_deleted``).

Only a chat that is stored is purged: memory left by chats deleted earlier is proposed
through the approval queue (#17038), never removed here.
"""

from __future__ import annotations

import os

from fastapi import HTTPException

from api.schemas_chat_memory import MemoryCleanupResult
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.path_validator import validate_relative_path

logger = get_logger(__name__)


async def _delete_verbatim(session_id: str) -> int:
    from memory.verbatim_store import get_verbatim_store

    return await (await get_verbatim_store()).delete_session(session_id)


async def _delete_past_questions(session_id: str) -> int:
    from memory.trajectory_store import get_trajectory_store

    return await (await get_trajectory_store()).delete_session(session_id)


async def purge_chat_memory(session_id: str) -> dict:
    """Delete one chat's rows from both stores; a store that fails is reported, the other still runs."""
    result = MemoryCleanupResult().model_dump()
    if not session_id:
        return result
    stores = (
        ("verbatim_turns_deleted", "verbatim_error", "verbatim turns", _delete_verbatim),
        ("past_questions_deleted", "past_questions_error", "past questions", _delete_past_questions),
    )
    for count_key, error_key, label, delete in stores:
        try:
            result[count_key] = await delete(session_id)
        except Exception as exc:
            logger.error("Could not delete the %s of session %s: %s", label, session_id, exc, exc_info=True)
            result[error_key] = f"the {label} could not be deleted"
    return result


async def _chat_is_stored(manager, session_id: str) -> bool:
    """True when the session has a chat file, in either of the formats a delete removes."""
    from chat_history.file_io import run_in_chat_io_executor

    directory = manager.chats_directory()
    for name in (f"{session_id}_chat.json", f"chat_{session_id}.json"):
        path = str(validate_relative_path(name, directory))
        if await run_in_chat_io_executor(os.path.exists, path):
            return True
    return False


async def purge_memory_before_delete(manager, session_id: str) -> dict | None:
    """Purge a stored chat's memory; None when there is no such chat, 503 when a store failed."""
    if not session_id or not await _chat_is_stored(manager, session_id):
        return None
    result = await purge_chat_memory(session_id)
    errors = [result[key] for key in ("verbatim_error", "past_questions_error") if result[key]]
    if errors:
        detail = f"The chat was not deleted: {' and '.join(errors)}. Try deleting it again."
        raise HTTPException(status_code=503, detail=detail)
    return result


async def purge_memory_after_delete(session_id: str, before: dict | None) -> dict:
    """Sweep what was saved while the chat was being deleted, and add it to the first pass."""
    if before is None:
        return MemoryCleanupResult().model_dump()
    after = await purge_chat_memory(session_id)
    for key in ("verbatim_turns_deleted", "past_questions_deleted"):
        after[key] += before[key]
    return after
