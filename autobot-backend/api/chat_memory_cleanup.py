# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting a chat deletes its saved memory: verbatim turns and past questions (#23894).

Both happen under the session lease, memory first, and only for a chat that is stored: a
refused delete touches nothing, and a store that cannot be cleared keeps the chat so the
user can delete it again. A second pass after the delete takes what an in-flight turn
saved in between.

Memory left by chats deleted earlier is proposed through the approval queue (#17038),
never removed here.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable

from fastapi import HTTPException

from api.schemas_chat_memory import MemoryCleanupResult
from autobot_shared.async_compat import finish_through_cancel
from autobot_shared.logging_manager import get_logger
from constants.ttl_constants import TIMEOUT_HTTP_LONG

logger = get_logger(__name__)

#: How long one store may take. A cancelled delete waits for the store in progress, and the vector client has no limit.
STORE_DELETE_LIMIT_S = TIMEOUT_HTTP_LONG

#: Past the limit the store call in progress goes on in its thread, and the steps after it do not run.
_UNKNOWN = "it is not known whether the"

CHAT_KEPT = "The chat could not be deleted and is still there, but its saved memory is already gone. Try again."


class MemoryCleanupRefused(HTTPException):
    """The 503 that keeps a chat; *cleanup* is what had left the memory stores by then, for the audit row (#21988)."""

    def __init__(self, detail: str, cleanup: dict) -> None:
        super().__init__(status_code=503, detail=detail)
        self.cleanup = cleanup


async def _delete_verbatim(session_id: str) -> int:
    from memory.verbatim_store import get_verbatim_store

    return await (await get_verbatim_store()).delete_session(session_id)


async def _delete_past_questions(session_id: str) -> int:
    from memory.trajectory_store import get_trajectory_store

    return await (await get_trajectory_store()).delete_session(session_id)


def empty_cleanup() -> dict:
    """The result of a cleanup that has removed nothing yet."""
    return MemoryCleanupResult().model_dump()


def outcome_unknown(cleanup: dict) -> bool:
    """Whether a store ran past its limit in *cleanup*, so that its rows may still go, or be gone already."""
    return any(key.endswith("_error") and (value or "").startswith(_UNKNOWN) for key, value in cleanup.items())


async def purge_chat_memory(session_id: str, into: dict | None = None) -> dict:
    """Delete one chat's rows from both stores; a store that fails is reported, the other still runs.

    What went is added to *into* store by store, so a caller that is cancelled halfway still has it: the store
    being cleared is let finish first.
    """
    result = empty_cleanup() if into is None else into
    if not session_id:
        return result
    stores = (
        ("verbatim_turns_deleted", "verbatim_error", "verbatim turns", _delete_verbatim),
        ("past_questions_deleted", "past_questions_error", "past questions", _delete_past_questions),
    )

    async def _purge(count_key: str, error_key: str, label: str, delete: Callable[[str], Awaitable[int]]) -> None:
        try:
            result[count_key] += await asyncio.wait_for(delete(session_id), STORE_DELETE_LIMIT_S)
        except TimeoutError:
            logger.error("Deleting the %s of session %s took too long; its outcome is unknown", label, session_id)
            result[error_key] = f"{_UNKNOWN} {label} were deleted"
        except Exception as exc:  # the type only: a store's message may quote what it holds
            logger.error("Could not delete the %s of session %s (%s)", label, session_id, type(exc).__name__)
            result[error_key] = f"the {label} could not be deleted"

    for store in stores:
        await finish_through_cancel(_purge(*store), name="chat memory cleanup")
    return result


async def _chat_is_stored(manager, session_id: str) -> bool:
    from chat_history.session_file import chat_is_stored

    return await chat_is_stored(manager, session_id)


async def purge_memory_before_delete(manager, session_id: str, into: dict | None = None) -> dict | None:
    """Purge a stored chat's memory; None when there is no such chat, 503 when a store failed.

    Call it under the session lease (:func:`memory_purged_for_delete`).
    """
    if not session_id or not await _chat_is_stored(manager, session_id):
        return None
    result = await purge_chat_memory(session_id, into)
    errors = [result[key] for key in ("verbatim_error", "past_questions_error") if result[key]]
    if errors:
        detail = f"The chat was not deleted: {' and '.join(errors)}. Try deleting it again."
        raise MemoryCleanupRefused(detail, result)
    return result


@asynccontextmanager
async def memory_purged_for_delete(manager, session_id: str, into: dict | None = None) -> AsyncIterator[dict | None]:
    """Hold the session lease, purge the chat's memory (counted in *into*), and let the body delete the chat.

    The lease is re-entrant in this task, so ``delete_session`` in the body joins it. A body
    that fails and leaves the chat stored answers that the memory is gone, never "not found".
    """
    from chat_history.session_lease import session_lease

    async with session_lease(session_id, "delete_session"):
        before = await purge_memory_before_delete(manager, session_id, into)
        try:
            yield before
        except Exception as exc:
            if before is None or not await _chat_is_stored(manager, session_id):
                raise
            logger.error("Session %s kept after its memory was deleted (%s)", session_id, type(exc).__name__)
            raise MemoryCleanupRefused(CHAT_KEPT, before) from exc


async def kept_chat_errors(manager, session_id: str, before: dict | None) -> list[str]:
    """For a route that reports errors in its answer: say so when the purged chat is still stored."""
    if before is None or not await _chat_is_stored(manager, session_id):
        return []
    return [CHAT_KEPT]


async def purge_memory_after_delete(session_id: str, before: dict | None) -> dict:
    """Sweep what was saved while the chat was being deleted, and add it to the first pass, *before*."""
    if before is None:
        return empty_cleanup()
    after = await purge_chat_memory(session_id, before)
    for key, store in (("verbatim_error", "verbatim turns"), ("past_questions_error", "past questions")):
        if after[key]:  # the chat is gone, so nothing will retry this
            logger.error("Deleted session %s may have rows left in the %s store", session_id, store)
    return after


def memory_cleanup_of(response: Any) -> dict:
    """``{"memory_cleanup": ...}`` taken from the canonical delete response, for a route that wraps it."""
    body = getattr(response, "body", None)
    if body is None:
        return {}
    return {"memory_cleanup": json.loads(body)["data"].get("memory_cleanup")}
