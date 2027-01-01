# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting a chat deletes its saved memory: verbatim turns, past questions and graph facts (#23894, #23904).

All of it happens under the session lease, memory first, and only for a chat that is stored: a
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
from dataclasses import dataclass
from functools import partial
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
_ERROR_KEYS = (
    ("verbatim_error", "verbatim turns"),
    ("past_questions_error", "past questions"),
    ("graph_facts_error", "memory graph facts"),
)
_graph = None


class _ChatOwners:
    """The identities a stored chat records as its owner, read once: the chat is gone on the second pass."""

    def __init__(self, manager, session_id: str, owners: set | None = None) -> None:
        self._manager, self._session_id, self._owners = manager, session_id, owners
        self.kept: set = set()  # entities this chat wrote that stay, over both passes

    async def __call__(self) -> set:
        if self._owners is None:
            from chat_history.owner_keys import GRAPH_OWNER_KEYS

            try:
                metadata = await self._manager._stored_metadata(self._session_id) or {}
            except Exception as exc:  # an unreadable owner is no owner: every graph fact stays and is counted
                logger.warning("The owner of session %s could not be read (%s)", self._session_id, type(exc).__name__)
                metadata = {}
            self._owners = {str(metadata[key]) for key in GRAPH_OWNER_KEYS if metadata.get(key)}
        return self._owners


def known_owners(session_id: str, owner_id: str) -> _ChatOwners:
    """For a caller that created the chat and knows its graph owner: the stored chat is not read for it."""
    return _ChatOwners(None, session_id, {owner_id})


async def _chat_graph():
    global _graph
    if _graph is None:
        from autobot_memory_graph import AutoBotMemoryGraph

        graph = AutoBotMemoryGraph()
        await graph.initialize()
        if graph.redis_client is None:  # initialize() does not raise then; keeping it would fail every delete
            raise ConnectionError("the memory graph has no store connection")
        _graph = graph
    return _graph


@dataclass
class ChatMemoryPurge:
    """The first pass over a chat's memory: what went, and whose graph facts the second pass may take."""

    result: dict
    owners: _ChatOwners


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


async def _delete_graph_facts(owners: _ChatOwners, result: dict, session_id: str) -> int:
    """Remove the chat's graph facts; the entries that stay are counted in *result* over both passes."""
    removed, kept = await (await _chat_graph()).forget_chat(session_id, await owners())
    owners.kept |= kept
    result["graph_facts_kept"] = len(owners.kept)
    return removed


def empty_cleanup() -> dict:
    """The result of a cleanup that has removed nothing yet."""
    return MemoryCleanupResult().model_dump()


def outcome_unknown(cleanup: dict) -> bool:
    """Whether a store ran past its limit in *cleanup*, so that its rows may still go, or be gone already."""
    return any(key.endswith("_error") and (value or "").startswith(_UNKNOWN) for key, value in cleanup.items())


async def purge_chat_memory(session_id: str, into: dict | None = None, owners: _ChatOwners | None = None) -> dict:
    """Delete one chat's memory from every store; one that fails is reported, the others still run.

    *owners* names whose graph facts may go; without it the graph is left alone.

    What went is added to *into* store by store, so a caller that is cancelled halfway still has it: the store
    being cleared is let finish first.
    """
    result = empty_cleanup() if into is None else into
    if not session_id:
        return result
    stores = [
        ("verbatim_turns_deleted", "verbatim_error", "verbatim turns", _delete_verbatim),
        ("past_questions_deleted", "past_questions_error", "past questions", _delete_past_questions),
    ]
    if owners is not None:
        forget = partial(_delete_graph_facts, owners, result)
        stores.append(("graph_facts_deleted", "graph_facts_error", "memory graph facts", forget))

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


async def purge_memory_before_delete(manager, session_id: str, into: dict | None = None) -> ChatMemoryPurge | None:
    """Purge a stored chat's memory; None when there is no such chat, 503 when a store failed.

    Call it under the session lease (:func:`memory_purged_for_delete`).
    """
    if not session_id or not await _chat_is_stored(manager, session_id):
        return None
    owners = _ChatOwners(manager, session_id)
    result = await purge_chat_memory(session_id, into, owners)
    errors = [result[key] for key, _store in _ERROR_KEYS if result[key]]
    if errors:
        detail = f"The chat was not deleted: {' and '.join(errors)}. Try deleting it again."
        raise MemoryCleanupRefused(detail, result)
    return ChatMemoryPurge(result, owners)


@asynccontextmanager
async def memory_purged_for_delete(
    manager, session_id: str, into: dict | None = None
) -> AsyncIterator[ChatMemoryPurge | None]:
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
            raise MemoryCleanupRefused(CHAT_KEPT, before.result) from exc


async def kept_chat_errors(manager, session_id: str, before: ChatMemoryPurge | None) -> list[str]:
    """For a route that reports errors in its answer: say so when the purged chat is still stored."""
    if before is None or not await _chat_is_stored(manager, session_id):
        return []
    return [CHAT_KEPT]


async def purge_memory_after_delete(session_id: str, before: ChatMemoryPurge | None) -> dict:
    """Sweep what was saved while the chat was being deleted, and add it to the first pass, *before*."""
    if before is None:
        return empty_cleanup()
    after = await purge_chat_memory(session_id, before.result, before.owners)
    for key, store in _ERROR_KEYS:
        if after[key]:  # the chat is gone, so nothing will retry this
            logger.error("Deleted session %s may have rows left in the %s store", session_id, store)
    await _discard_kept_ids(session_id, before.owners, after)
    return after


async def _discard_kept_ids(session_id: str, owners: _ChatOwners, result: dict) -> None:
    """Drop the graph's memory of what was kept, once the chat is gone and the count is in the answer."""
    if result["graph_facts_error"] or not result["graph_facts_kept"]:
        return
    try:
        if not await _chat_is_stored(owners._manager, session_id):
            await (await _chat_graph()).discard_kept(session_id)
    except Exception as exc:  # it expires by itself
        logger.warning("Could not drop the kept-facts record of session %s (%s)", session_id, type(exc).__name__)


def kept_facts_notice(result: dict | None) -> str | None:
    """What to tell the user when facts of a deleted chat stay, or may stay, in the memory graph."""
    kept = (result or {}).get("graph_facts_kept")
    if (result or {}).get("graph_facts_error"):  # after the chat is gone nothing retries this
        note = "The chat was deleted, but memory graph facts may remain: the graph could not be fully cleared."
        return f"{note} Entries known to be kept: {kept}." if kept else note
    if not kept:
        return None
    return (
        f"The chat was deleted, but memory graph entries it wrote to were kept ({kept}): "
        "another writer or owner, or not provably this chat's alone."
    )


def memory_cleanup_of(response: Any) -> dict:
    """``{"memory_cleanup": ...}`` taken from the canonical delete response, for a route that wraps it."""
    body = getattr(response, "body", None)
    if body is None:
        return {}
    return {"memory_cleanup": json.loads(body)["data"].get("memory_cleanup")}
