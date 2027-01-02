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

Each failed vector delete is counted on ``kb:stats`` as ``vector_delete_failures``. The cached fact rows are
dropped only when a store may have changed: a refused delete changed nothing, so it does not invalidate.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Dict, List, NamedTuple

from autobot_shared.content_digest import fact_dedup_key
from autobot_shared.fact_key_families import FACT_ORIGIN_SESSION_PREFIX
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.category_quarantine import (
    read_fact_hash_stamp,
    restore_category,
    take_fact_hash_as_read,
    unindex_deleted_fact,
)
from knowledge.fact_aggregate import invalidate_fact_rows
from knowledge.fact_claim import deleting_under_claim
from knowledge.fact_content_hash import drop_fact_mapping
from knowledge.fact_projection import project_again_if_stored
from knowledge.quarantine import not_quarantined
from knowledge.serving import TRUST_FIELD, not_superseded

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


#: The trust state of an entry a person still has to review (``api/knowledge_verification.py``).
_AWAITS_REVIEW = "pending_review"


def is_held_back(fact_like: Any) -> bool:
    """In quarantine, or waiting for a person (to review it, or to approve its removal): no clean-up takes it."""
    metadata = fact_like.get("metadata")
    state = metadata.get(TRUST_FIELD) if isinstance(metadata, dict) else None
    if isinstance(state, str) and state.strip().lower() == _AWAITS_REVIEW:
        return True
    return not (not_quarantined(fact_like) and not_superseded(fact_like))


class CleanupTally(NamedTuple):
    """What a clean-up deleted: how many went, which went incompletely, and which did not go."""

    deleted: int
    incomplete: List[str]
    not_deleted: List[str]

    def counting(self, fact_id: str, result: Dict[str, Any], row: Dict[str, Any] | None) -> "CleanupTally":
        """This tally with one delete's *result*; *row* is the row that was named to it, if any."""
        if result.get("status") == "success":
            return self._replace(deleted=self.deleted + 1)
        if row is not None and result.get("message") == _CLEANUP_FAILED_AFTER_ROW:
            return self._replace(incomplete=[*self.incomplete, fact_id])
        if result.get("message") == FACT_NOT_FOUND:
            return self
        return self._replace(not_deleted=[*self.not_deleted, fact_id])


def _as_the_row_holds_it(fact: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """*fact*, as read from its hash, with the metadata of its *row*; what only the hash counts, such as use, stays."""
    held = row.get("metadata") or {}
    metadata = {**(fact.get("metadata") or {}), **held}
    return {**fact, "metadata": metadata, "timestamp": held.get("timestamp") or fact.get("timestamp")}


class _ProjectionCleanupFailed(Exception):
    """The durable row is already gone; a later projection or mapping step raised (``__cause__`` holds why)."""


class FactDeleteMixin:
    """The delete path of the knowledge base's facts."""

    async def _cleanup_fact_mappings(self, fact_id: str, content: str, metadata: Dict[str, Any]) -> None:
        """Clean up Redis mappings for a deleted fact (#620, #688): content hash, unique key, session and ownership."""
        from background_vectorization import PENDING_SET_KEY  # local, as in facts.py: it imports the KB stack

        await asyncio.to_thread(self.redis_client.srem, PENDING_SET_KEY, fact_id)  # #21522: nothing left to vectorize
        if content:
            await drop_fact_mapping(self.redis_client, "content_hash:%s" % fact_dedup_key(content), fact_id)

        if unique_key := metadata.get("unique_key"):
            await drop_fact_mapping(self.redis_client, "unique_key:man_page:%s" % unique_key, fact_id)

        await asyncio.to_thread(self.redis_client.delete, "%s%s" % (FACT_ORIGIN_SESSION_PREFIX, fact_id))
        if getattr(self, "ownership_manager", None):  # #16685: None when not initialised -- skip, never crash
            await self.ownership_manager.cleanup_ownership_indexes(fact_id, metadata)

    async def _cleanup_replaced_mappings(
        self, fact_id: str, content: str, metadata: Dict[str, Any], newer: Dict[str, Any]
    ) -> None:
        """The mappings of a removed fact that the *newer* row under its id does not own."""
        if content and fact_dedup_key(content) != fact_dedup_key(newer.get("content") or ""):
            await drop_fact_mapping(self.redis_client, "content_hash:%s" % fact_dedup_key(content), fact_id)
        unique_key = metadata.get("unique_key")
        if unique_key and unique_key != (newer.get("metadata") or {}).get("unique_key"):
            await drop_fact_mapping(self.redis_client, "unique_key:man_page:%s" % unique_key, fact_id)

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

    async def _take_hash_without_row(
        self, fact_id: str, read: Dict[str, Any]
    ) -> tuple[Dict[str, Any] | None, int, str | None]:
        """``(newer row, hash taken, its category)``: the hash goes only while no row is stored under the id.

        A hash rewritten since *read* with still no row belongs to none: a write stores its row first. It is taken
        then, as it stands before that second look for the row.
        """
        from knowledge import fact_store  # lazy, as in fact_projection.py

        if (newer := await fact_store.load_fact(fact_id)) is not None:
            # The deleted fact's own hash, if the newer write has not replaced it yet: it is filled from the new row.
            _, category_id = await take_fact_hash_as_read(self.redis_client, fact_id, read)
            return newer, 0, category_id
        taken, category_id = await take_fact_hash_as_read(self.redis_client, fact_id, read)
        if taken < 0:
            rewritten = await read_fact_hash_stamp(self.redis_client, fact_id)
            if (newer := await fact_store.load_fact(fact_id)) is None:
                taken, category_id = await take_fact_hash_as_read(self.redis_client, fact_id, rewritten)
        return (newer if newer is not None else {} if taken < 0 else None), taken, category_id

    async def _drop_left_projections(
        self,
        fact_id: str,
        decoded: Dict[str, Any],
        metadata: Dict[str, Any],
        row_removed: bool,
        had_row: bool,
        categories: List[str],
    ) -> bool:
        """The projections of a fact whose row was seen to before. No row is deleted here (#24249, #24389).

        A write may have stored the id again since: the hash, the vectors and the mappings its row owns stay.
        The removed row still gives up its count, as the newer one counted itself when it was inserted (#24338).
        ``False`` when there was neither a row nor a hash. Of two deletes of one id, one counts it: the one that
        removed the row, and when there was no row, the one that took the hash. The other cleans up without counting.
        The category a taken hash named is added to *categories*, for a fact that is stored again meanwhile.
        """
        content = decoded.get("content", "")
        try:
            newer, taken, category_id = await self._take_hash_without_row(fact_id, decoded)
            if category_id:
                categories.append(category_id)
            if newer is not None:
                await self._cleanup_replaced_mappings(fact_id, content, metadata, newer)
                if row_removed:
                    await self._uncount_fact()
                return True
        except Exception as exc:
            raise _ProjectionCleanupFailed(str(exc)) from exc
        if not (taken or row_removed):
            return False
        await self._drop_projections(fact_id, content, metadata, category_id, row_removed or not had_row)
        return True

    async def _serve_if_stored_again(self, fact_id: str, categories: List[str]) -> None:
        """After a delete cleaned up: what a write stored under the id meanwhile is projected again (#24249, #24389).

        The clean-up takes keys away by the id, the text or the category, and a write that came in between used the
        same ones. That write committed its row before it projected anything. So either this look, after the last
        key is gone, finds the row and sets every key again, or the row comes later and all of its keys with it.
        The reconciler looks whether the vector is there, and embeds the text when it is not. The category is in no
        row, so it is set from *categories*, what the taken hash named (#24338). Never raises.
        """
        try:
            if await project_again_if_stored(self, fact_id):
                for category_id in categories:
                    await restore_category(self.redis(), fact_id, category_id)
                logger.info("Fact %s was stored again during its delete; its projections are written again", fact_id)
        except Exception as exc:
            logger.error("Fact %s: could not look for a newer row after its delete: %s", fact_id, type(exc).__name__)

    async def _uncount_fact(self) -> None:
        """One fact, and its vector, less on ``kb:stats``."""
        await asyncio.gather(self._decrement_stat("total_facts"), self._decrement_stat("total_vectors"))

    async def _drop_projections(
        self, fact_id: str, content: str, metadata: Dict[str, Any], category_id: str | None, count: bool
    ) -> None:
        try:
            await self._cleanup_fact_mappings(fact_id, content, metadata)
            if count:
                await self._uncount_fact()
        except Exception as exc:
            raise _ProjectionCleanupFailed(str(exc)) from exc
        await unindex_deleted_fact(self.redis(), fact_id, category_id)  # #21984: last; logs, never fails the delete

    @deleting_under_claim
    async def delete_fact(self, fact_id: str, *, _skip_bm25_refresh: bool = False) -> dict:
        """Delete a fact: vector first, then row and mappings (#620, #21261).

        ``_skip_bm25_refresh``: bulk callers set it and call ``_schedule_bm25_refresh()`` once after (#2079).
        Returns ``{"status": "success", ...}`` or ``{"status": "error", "message": ...}``;
        a vector failure keeps the fact.
        """
        from knowledge import fact_store  # lazy, as in fact_projection.py

        self.ensure_initialized()
        try:
            current = await self._read_fact_for_write(fact_id)
            if current is None:
                return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}
            had_row = await fact_store.load_fact(fact_id) is not None  # before the row goes: who counts the delete
            if (failed := await self._vector_delete_or_none(fact_id)) is not None:
                return failed  # nothing changed: no invalidation
        except Exception as e:
            logger.error("Failed to delete fact %s: %s", fact_id, e)
            return {"status": "error", "message": "Knowledge operation failed"}
        return await self._finish_delete(fact_id, current, _skip_bm25_refresh, had_row=had_row)

    @deleting_under_claim
    async def delete_fact_if_unchanged(
        self, fact_id: str, checked: Dict[str, Any] | None, *, _skip_bm25_refresh: bool = False
    ) -> dict:
        """:meth:`delete_fact` for a fact that was checked first: it does nothing once the row holds something else.

        *checked* is what ``fact_store.load_fact`` gave when the fact was judged, ``None`` for a fact without a row.
        ``{"status": "changed", ...}`` says that the fact was replaced since then and is kept (#24249, #24293).
        """
        from knowledge import fact_store  # lazy, as in fact_projection.py

        self.ensure_initialized()
        vector_gone = False

        async def _drop_vector() -> dict | None:
            nonlocal vector_gone
            failed = await self._vector_delete_or_none(fact_id)
            vector_gone = failed is None
            return failed

        try:
            current = await self._read_fact_for_write(fact_id)
            if current is None:
                return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}
            outcome = await fact_store.delete_fact_as_checked(fact_id, checked, _drop_vector)
        except Exception as e:
            logger.error("Failed to delete fact %s: %s", fact_id, e)
            if not vector_gone:
                return {"status": "error", "message": "Knowledge operation failed"}
            invalidate_fact_rows(self)
            return {"status": "error", "message": _ROW_FAILED_AFTER_VECTOR}
        if isinstance(outcome, dict):
            return outcome  # the vector delete failed; nothing changed
        if outcome == "changed":
            return {"status": "changed", "message": "The fact changed after it was checked", "fact_id": fact_id}
        if outcome == "gone":
            return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}
        return await self._finish_delete(fact_id, current, _skip_bm25_refresh, handled=checked is not None)

    async def _finish_delete(
        self, fact_id: str, current: tuple, skip_bm25_refresh: bool, handled: bool | None = None, had_row: bool = False
    ) -> dict:
        """The row and projections after the vector is gone; invalidates the cached rows since a store changed.

        *handled* is ``None`` while the row is still to be deleted: it goes first (#15663: it is the fact). Else
        the row was seen to before, and the value says whether there was one to remove. Either way the
        projections are cleaned with a look for a fact stored again meanwhile (#24249, #24389).
        """
        from knowledge import fact_store  # lazy, as in fact_projection.py

        decoded, metadata = current
        categories: List[str] = []
        try:
            if handled is None:
                handled = await fact_store.delete_fact(fact_id)
            found = await self._drop_left_projections(fact_id, decoded, metadata, handled, had_row, categories)
            if not found:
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
            if handled is not None:
                await self._serve_if_stored_again(fact_id, categories)
            invalidate_fact_rows(self)

    async def _prune_chosen_facts(
        self, fact_ids: List[str], still_qualifies: Callable[[Dict[str, Any]], bool]
    ) -> tuple[int, int]:
        """Delete the facts a clean-up chose, each only if it still qualifies as it stands now (#24188).

        One that is held back (``is_held_back``) by now is kept. Returns how many were deleted, and how many were
        kept because they changed.
        A fact without its Redis hash is left alone and counted as neither: its usage counters are unknown.
        The delete names the row as it was checked, so a fact replaced meanwhile is kept as well (#24249). A write
        stores its row before its hash, so the fact is judged as each of the two holds it: the row that goes is
        then always one that was judged.
        """
        from knowledge import fact_store  # lazy, as in fact_projection.py

        def _qualifies(fact: Dict[str, Any]) -> bool:
            return not is_held_back(fact) and still_qualifies(fact)

        pruned = kept = 0
        for fact_id in fact_ids:
            try:
                checked = await fact_store.load_fact(fact_id)  # before the look at the hash: a row is written first
                current = await asyncio.to_thread(self.get_fact, fact_id)
                if current is None:
                    logger.info("Clean-up: fact %s has no hash any more; left as it is", fact_id)
                elif not _qualifies(current):
                    kept += 1
                elif checked is not None and (
                    current.get("content") != checked["content"]
                    or not _qualifies(_as_the_row_holds_it(current, checked))
                ):
                    kept += 1  # the row is newer than the hash
                else:
                    result = await self.delete_fact_if_unchanged(fact_id, checked, _skip_bm25_refresh=True)
                    pruned += result.get("status") == "success"
                    kept += result.get("status") == "changed" or bool(result.get("busy"))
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


def _judged_in_both(
    judged: Callable[[str, str], bool], fact_id: str, content: Any, raw: str, row: Dict[str, Any] | None
) -> bool:
    """Whether *judged* picks the fact both as its hash and as its row hold it.

    Other text in the row keeps it, and so does being held in either.
    """
    try:
        in_hash = json.loads(raw)
    except ValueError:
        in_hash = {}
    in_hash = in_hash if isinstance(in_hash, dict) else {}
    if is_held_back({"metadata": in_hash}) or not judged(fact_id, raw):
        return False
    if row is None:
        return True
    merged = {**in_hash, **(row["metadata"] or {})}
    if content != row["content"] or is_held_back({"metadata": merged}):
        return False
    return judged(fact_id, json.dumps(merged))


async def delete_facts_still_judged(kb: Any, fact_ids: List[str], judged: Callable[[str, str], bool]) -> CleanupTally:
    """Delete, by the one delete, each fact that *judged* still picks and that is not held.

    An incomplete one lost its row while a later clean-up step failed; one that did not go, because it changed, is
    busy or a store failed, is named. *judged* takes the metadata and may read files, so it runs off the event loop.
    A write stores its row before its hash, so both are judged, and the row is read first: a fact replaced after
    that is kept.
    """
    from knowledge import fact_store  # lazy, as in fact_projection.py

    removal = CleanupTally(0, [], [])
    try:
        for fact_id in fact_ids:
            checked = await fact_store.load_fact(fact_id)
            held = await kb.redis().hmget(f"fact:{fact_id}", ["content", "metadata"])
            content, raw = (decode_redis_value(value) for value in held)
            if not raw or not await asyncio.to_thread(_judged_in_both, judged, fact_id, content, raw, checked):
                continue
            result = await kb.delete_fact_if_unchanged(fact_id, checked, _skip_bm25_refresh=True)
            removal = removal.counting(fact_id, result, checked)
    finally:  # an error half way leaves the facts before it deleted
        after_deleting(kb, removal.deleted + len(removal.incomplete), len(fact_ids))
    return removal


def after_deleting(kb: Any, deleted: int, asked: int) -> None:
    """Say how many of the *asked* facts went and refresh the keyword index, once."""
    if deleted:
        logger.info("Deleted %d of %d facts", deleted, asked)
        kb._schedule_bm25_refresh()
