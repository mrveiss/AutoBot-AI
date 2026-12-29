# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``delete_fact`` and its two projections, split out of ``facts.py`` (#21261); also a session's deletes.

Order: the vector goes FIRST, the durable row and the Redis mappings after. A failed vector delete returns
``status: error`` with the row still in place, so the fact stays findable and a retry finishes the job; the
reverse order left a vector no row pointed at, still returned by search, with a success reported. If the vector
goes and the row delete then fails, the fact is merely unsearchable (re-vectorizable), never a stale hit. If the
row goes and only the mapping cleanup fails, the message says the cleanup is incomplete (nothing to re-vectorize).

Each failed vector delete is counted on ``kb:stats`` as ``vector_delete_failures``; an approved leftover repair
sets it to what is still outstanding (#23099). The cached fact rows are dropped only when a store may have
changed: a refused delete changed nothing, so it does not invalidate.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, List

from autobot_shared.content_digest import fact_dedup_key
from autobot_shared.fact_key_families import FACT_ORIGIN_SESSION_PREFIX
from autobot_shared.logging_manager import get_logger
from knowledge.category_quarantine import unindex_deleted_fact
from knowledge.fact_aggregate import invalidate_fact_rows
from knowledge.quarantine import not_quarantined
from knowledge.serving import not_superseded

logger = get_logger(__name__)

#: ``kb:stats`` field counting vector deletes that failed (a stale-vector risk an operator can read).
FACT_NOT_FOUND = "Fact not found"  # delete_fact message when the fact is absent; callers compare against this
VECTOR_DELETE_FAILURES_STAT = "vector_delete_failures"

_VECTOR_FAILED = "Vector delete failed; the fact was not deleted and can be retried"
_ROW_FAILED_AFTER_VECTOR = (
    "The vector was deleted but the fact row delete failed; the fact is unsearchable until re-vectorized"
)
_CLEANUP_FAILED_AFTER_ROW = (
    "The fact row was deleted but cleanup of its mappings and counters is incomplete; "
    "the fact is gone and nothing needs re-vectorizing"
)

#: What LlamaIndex stores as ``document_id`` for a row written without one; never the id of a fact.
_NO_FACT_IDS = (None, "", "None")


async def delete_fact_vector(vector_store: Any, fact_id: str) -> None:
    """Delete every vector of one fact; raises on failure (#21945).

    The inline and buffered writers key the row by the fact id and record no ``document_id``, so LlamaIndex's
    ``delete(ref_doc_id)`` alone matches nothing. Rows the reconciler wrote under fresh ids carry ``document_id``.
    No fact writer stores a row under another id with the fact in ``fact_id`` alone.
    Those id-less rows store ``document_id="None"``, so an empty or ``"None"`` id would match every one of them.
    """
    if fact_id in _NO_FACT_IDS:
        raise ValueError("no fact id given; nothing deleted")
    collection = getattr(vector_store, "_collection", None)
    if collection is not None:
        await asyncio.to_thread(collection.delete, ids=[fact_id])
    await asyncio.to_thread(vector_store.delete, fact_id)


class _ProjectionCleanupFailed(Exception):
    """The durable row is already gone; a later projection or mapping step raised (``__cause__`` holds why)."""


class FactDeleteMixin:
    """The delete path of the knowledge base's facts."""

    async def _cleanup_fact_mappings(self, fact_id: str, content: str, metadata: Dict[str, Any]) -> None:
        """Clean up Redis mappings for a deleted fact (#620, #688): content hash, unique key, session and ownership."""
        from background_vectorization import PENDING_SET_KEY  # local, as in facts.py: it imports the KB stack

        await asyncio.to_thread(self.redis_client.srem, PENDING_SET_KEY, fact_id)  # #21522: nothing left to vectorize
        if content:
            await asyncio.to_thread(self.redis_client.delete, "content_hash:%s" % fact_dedup_key(content))

        if unique_key := metadata.get("unique_key"):
            await asyncio.to_thread(self.redis_client.delete, "unique_key:man_page:%s" % unique_key)

        await asyncio.to_thread(self.redis_client.delete, "%s%s" % (FACT_ORIGIN_SESSION_PREFIX, fact_id))
        if getattr(self, "ownership_manager", None):  # #16685: None when not initialised -- skip, never crash
            await self.ownership_manager.cleanup_ownership_indexes(fact_id, metadata)

    async def _delete_fact_from_vector_store(self, fact_id: str) -> None:
        """Delete the fact's vector (#620). RAISES on failure: the caller must not report a delete that left it."""
        if (buffer := getattr(self, "_write_buffer", None)) is not None:
            await buffer.discard(fact_id)  # else the next flush would write it after the delete (#23881)
        if self.vector_store:
            await delete_fact_vector(self.vector_store, fact_id)

    async def _vector_delete_or_none(self, fact_id: str) -> dict | None:
        """``None`` when the vector is gone; else the error result, after counting the failure durably."""
        try:
            await self._delete_fact_from_vector_store(fact_id)
            return None
        except Exception as exc:
            logger.error("Could not delete vector for fact %s, fact kept: %s", fact_id, exc)
            await self._increment_stat(VECTOR_DELETE_FAILURES_STAT)
            return {"status": "error", "message": _VECTOR_FAILED}

    async def settle_vector_delete_failures(self, outstanding: int) -> int:
        """Set the counter to the stale vectors still stored; returns what it held before (#23099)."""
        before = await self.redis().hget(self._stats_key, VECTOR_DELETE_FAILURES_STAT)
        await self.redis().hset(self._stats_key, VECTOR_DELETE_FAILURES_STAT, outstanding)
        return int(before or 0)

    async def _delete_row_and_projections(self, fact_id: str, content: str, metadata: Dict[str, Any]) -> bool:
        """Row first (#15663: it is the fact), then projections; ``False`` when a concurrent delete won."""
        removed, category_id = await self._durable_delete(fact_id)  # #21984: the category held at the DEL
        if not removed:
            return False
        try:
            await self._cleanup_fact_mappings(fact_id, content, metadata)
            await asyncio.gather(self._decrement_stat("total_facts"), self._decrement_stat("total_vectors"))
        except Exception as exc:
            raise _ProjectionCleanupFailed(str(exc)) from exc
        await unindex_deleted_fact(self.redis(), fact_id, category_id)  # #21984: last; logs, never fails the delete
        return True

    async def delete_fact(self, fact_id: str, *, _skip_bm25_refresh: bool = False) -> dict:
        """Delete a fact: vector first, then row and mappings (#620, #21261).

        ``_skip_bm25_refresh``: bulk callers set it and call ``_schedule_bm25_refresh()`` once after (#2079).
        Returns ``{"status": "success", ...}`` or ``{"status": "error", "message": ...}``;
        a vector failure keeps the fact.
        """
        self.ensure_initialized()
        try:
            current = await self._read_fact_for_write(fact_id)
            if current is None:
                return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}
            if (failed := await self._vector_delete_or_none(fact_id)) is not None:
                return failed  # nothing changed: no invalidation
        except Exception as e:
            logger.error("Failed to delete fact %s: %s", fact_id, e)
            return {"status": "error", "message": "Knowledge operation failed"}
        return await self._finish_delete(fact_id, current, _skip_bm25_refresh)

    async def _finish_delete(self, fact_id: str, current: tuple, skip_bm25_refresh: bool) -> dict:
        """The row and projections after the vector is gone; invalidates the cached rows since a store changed."""
        decoded, metadata = current
        try:
            if not await self._delete_row_and_projections(fact_id, decoded.get("content", ""), metadata):
                return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}
            if not skip_bm25_refresh:
                self._schedule_bm25_refresh()
            logger.info("Deleted fact %s", fact_id)
            return {"status": "success", "fact_id": fact_id, "action": "deleted"}
        except _ProjectionCleanupFailed as e:
            logger.error("Fact %s: %s: %s", fact_id, _CLEANUP_FAILED_AFTER_ROW, e)
            return {"status": "error", "message": _CLEANUP_FAILED_AFTER_ROW}
        except Exception as e:
            logger.error("Fact %s: %s: %s", fact_id, _ROW_FAILED_AFTER_VECTOR, e)
            return {"status": "error", "message": _ROW_FAILED_AFTER_VECTOR}
        finally:
            invalidate_fact_rows(self)

    async def _prune_chosen_facts(
        self, fact_ids: List[str], still_qualifies: Callable[[Dict[str, Any]], bool]
    ) -> tuple[int, int]:
        """Delete the facts a clean-up chose, each only if it still qualifies as it stands now (#24188).

        One that is held back by now (in quarantine, or waiting for a person to approve its removal) is kept, as the
        scan would leave it out. Returns how many were deleted, and how many were kept because they changed.
        A fact without its Redis hash is left alone and counted as neither: its usage counters are unknown.
        """
        pruned = kept = 0
        for fact_id in fact_ids:
            try:
                current = await asyncio.to_thread(self.get_fact, fact_id)
                if current is None:
                    logger.info("Clean-up: fact %s has no hash any more; left as it is", fact_id)
                elif not (not_quarantined(current) and not_superseded(current) and still_qualifies(current)):
                    kept += 1
                elif (await self.delete_fact(fact_id, _skip_bm25_refresh=True)).get("status") == "success":
                    pruned += 1
            except Exception as exc:
                logger.warning("Clean-up: fact %s was not deleted: %s", fact_id, exc)
        return pruned, kept

    async def _delete_single_fact_for_session(
        self,
        fact_id: str,
        session_id: str,
        important_ids: set,
        preserve_important: bool,
        result: Dict[str, Any],
    ) -> None:
        """Delete a single fact during session cleanup (Issue #665: extracted helper).

        Args:
            fact_id: Fact ID to process
            session_id: Session ID being cleaned up
            important_ids: Set of fact IDs to preserve
            preserve_important: Whether to preserve important facts
            result: Result dict to update with counts/errors
        """
        try:
            # Check if fact should be preserved
            if preserve_important and fact_id in important_ids:
                logger.debug("Preserving important fact %s from session %s", fact_id, session_id)
                result["preserved_count"] += 1
                return

            # Delete the fact
            delete_result = await self.delete_fact(fact_id)

            if delete_result.get("status") == "success":
                result["deleted_count"] += 1
            else:
                result["errors"].append(
                    {
                        "fact_id": fact_id,
                        "error": delete_result.get("message", "Unknown error"),
                    }
                )

        except Exception as e:
            logger.error("Failed to delete fact %s: %s", fact_id, e)
            result["errors"].append({"fact_id": fact_id, "error": "Fact deletion failed"})

    async def _process_session_facts_deletion(
        self,
        session_id: str,
        fact_ids: List[str],
        preserve_important: bool,
        result: Dict[str, Any],
    ) -> None:
        """Process deletion of all facts in a session. Issue #620.

        Args:
            session_id: Session ID being cleaned up
            fact_ids: List of fact IDs to process
            preserve_important: Whether to preserve important facts
            result: Result dict to update with counts
        """
        important_ids = set()
        if preserve_important:
            important_ids = await self._batch_check_important_facts(fact_ids)

        for fact_id in fact_ids:
            await self._delete_single_fact_for_session(fact_id, session_id, important_ids, preserve_important, result)

        await self._cleanup_session_tracking(session_id, fact_ids)
