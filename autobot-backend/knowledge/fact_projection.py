# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The half of a fact's lifecycle that treats Redis as a projection (#15663).

``FactsMixin`` writes facts; the methods here are the ones that only make sense
once the ``knowledge_facts`` row — not the ``fact:<id>`` hash — is the fact.
Each of them exists because a Redis key can be absent without the knowledge
being gone, which is precisely the state #12733 left the knowledge base in and
could not distinguish from an empty one:

* :meth:`FactProjectionMixin._read_fact_for_write` settles existence from the
  row when the hash is missing, instead of reporting "fact not found";
* the two lookups fall back to the row, so a stale dedup index cannot turn one
  fact into two;
* :meth:`FactProjectionMixin.rebuild_fact_projections` is the reconstruction
  ``autobot_shared/store_authority.py`` promises for this concept, which is what
  makes the Redis copy disposable rather than a second original.

``knowledge.fact_store`` is imported inside each method, never at module
scope: it brings the database models and the session factory with it, and
importing this file must not load the database layer for the many callers that
only use the Redis copy. No environment lacks SQLAlchemy; that was the reason
once (#15723).

Split out of ``facts.py`` rather than added to it: that module is a
grandfathered large file whose exemption freezes the size it was granted for
(#14236). The seam is real regardless — everything here is about the
relationship between the stores, not about what a fact is.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict

from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.content_digest import fact_dedup_key
from autobot_shared.fact_key_families import fact_keys_only
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.category_quarantine import take_fact_hash
from knowledge.fact_stream import FACT_KEY_PATTERN, FACT_SCAN_BATCH_SIZE
from knowledge.ingestion_visibility import BACKFILL_OUTCOMES, is_unowned, provenance_label
from knowledge.ownership import VisibilityLevel
from knowledge.ownership_index import ownership_changed
from knowledge.serving import STORE_CHROMA, clear_superseded, is_superseded
from knowledge.source_copies import is_own_copy
from knowledge.write_scope import current_caller_write

logger = get_logger(__name__)


class FactProjectionMixin:
    """Reads and rebuilds that treat the Redis fact keys as a derived copy."""

    async def _read_fact_for_write(self, fact_id: str) -> tuple[Dict[str, Any], Dict[str, Any]] | None:
        """The fact as it stands, for an update or a delete. ``None`` if unknown.

        Reads the Redis projection first because it is warm, and falls back to
        the durable row — which is the case #12733 could not survive: the hashes
        were gone, so every fact "did not exist" even though the knowledge was
        still recoverable. The row settles existence; Redis only makes it fast.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        fact_data = await asyncio.to_thread(self.redis_client.hgetall, "fact:%s" % fact_id)
        if fact_data:
            decoded = self._decode_fact_data(fact_data)
            raw = decoded.get("metadata")
            try:
                metadata = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            except (json.JSONDecodeError, TypeError):
                metadata = {}
            return decoded, metadata

        row = await fact_store.load_fact(fact_id)
        if row is None:
            return None
        logger.info("Fact %s served from the durable row; its Redis projection is missing", fact_id)
        return {"content": row["content"], "timestamp": ""}, row["metadata"]

    async def _fact_to_replace(self, fact_id: str) -> tuple[Dict[str, Any], Dict[str, Any]] | None:
        """What a write under *fact_id* replaces; ``None`` when the id is new."""
        return await self._read_fact_for_write(fact_id)

    @asynccontextmanager
    async def _replacing(self, fact_id: str, replaced: tuple | None, new_metadata: Dict[str, Any]) -> AsyncIterator:
        """Withdraw what the write inside replaces; when that write fails or is cut off, the earlier text comes back.

        What is stored is then projected again, and the fact is queued for the reconciler, which embeds it (#24057).
        It is queued only then: queued beforehand, the reconciler could write the earlier vector again just before
        the new one, which ChromaDB would then leave out.
        """
        if replaced is None:
            yield
            return
        try:
            await self._withdraw_replaced(fact_id, replaced, new_metadata)
            yield
        except BaseException:  # a time limit cancels the write
            await self.serve_what_is_stored(fact_id)
            raise

    async def serve_what_is_stored(self, fact_id: str) -> None:
        """Bring search back in line with the row, whichever text it holds. Never raises."""
        from background_vectorization import PENDING_SET_KEY
        from knowledge import fact_store

        try:
            if (row := await fact_store.load_fact(fact_id)) is not None:
                await self._project_fact_to_redis(fact_id, row["content"], row["metadata"])
        except Exception as exc:
            logger.warning("Could not project fact %s again: %s", fact_id, type(exc).__name__)
        try:
            await asyncio.to_thread(self.redis_client.sadd, PENDING_SET_KEY, fact_id)
        except Exception as exc:  # the reconciler's full scan still finds it
            logger.warning("Could not queue fact %s to be embedded again: %s", fact_id, type(exc).__name__)

    async def _withdraw_replaced(self, fact_id: str, replaced: tuple, new_metadata: Dict[str, Any]) -> None:
        """Take the text a new one replaces out of search and the duplicate check (#23881).

        The row and the hash are overwritten by the write that follows. The vector is not: ChromaDB's ``add`` leaves
        an id it has as it is, so search would go on finding the old words. And the old text's hash entry would
        answer a later write of those words with this fact, which no longer holds them. The vector goes first: when
        that fails nothing has changed yet, and the write is reported as failed.
        """
        decoded, metadata = replaced
        await self._delete_fact_from_vector_store(fact_id)
        if old_content := decoded.get("content"):
            key = "content_hash:%s" % fact_dedup_key(old_content)
            if decode_redis_value(await asyncio.to_thread(self.redis_client.get, key)) == fact_id:
                await asyncio.to_thread(self.redis_client.delete, key)
        if (old_key := metadata.get("unique_key")) and old_key != new_metadata.get("unique_key"):
            key = "unique_key:man_page:%s" % old_key
            if decode_redis_value(await asyncio.to_thread(self.redis_client.get, key)) == fact_id:
                await asyncio.to_thread(self.redis_client.delete, key)
        manager = getattr(self, "ownership_manager", None)
        if manager and ownership_changed(metadata, new_metadata):  # the write files it under its new owner
            await manager.cleanup_ownership_indexes(fact_id, {**metadata, "visibility": VisibilityLevel.SYSTEM})

    async def _serve_again_if_superseded(self, fact_id: str) -> None:
        """Clear the withheld-pending-removal mark of a fact an exact duplicate just re-used (#22617).

        The sync now relies on it again, so its proposed removal is moot. Never raises: the caller's answer is
        still "duplicate".
        """
        try:
            current = await self._read_fact_for_write(fact_id)
            if current is None or not is_superseded(current[1]):
                return
            result = await self.update_fact(fact_id, metadata=clear_superseded(STORE_CHROMA), touch=False)
            if isinstance(result, dict) and result.get("status") == "error":
                logger.warning("Fact %s is still withheld after an exact duplicate re-used it", fact_id)
        except Exception as exc:
            logger.warning("Could not serve fact %s again after an exact duplicate: %s", fact_id, exc)

    async def _check_for_duplicates(
        self, content: str, metadata: Dict[str, Any], *, hash_content: str | None = None, near_match: bool = False
    ) -> Dict[str, Any] | None:
        """
        Check for duplicate facts by unique_key, content hash, or, when asked, semantic similarity.

        Issue #281: Extracted helper for duplicate detection.
        Issue #3788: Added semantic similarity check via ChromaDB.
        #18122: an existing fact answers only a write it may answer (:meth:`_answers_write`), so the answer
        never names a fact the writer cannot read, and another person's private copy stops no one.

        Args:
            content: Fact content text (redacted -- what will actually be stored/embedded;
                used for the semantic-similarity check, which should compare against what
                stored embeddings actually represent)
            metadata: Fact metadata dict
            hash_content: What the exact-hash duplicate check hashes, if different from
                `content` (#13708 round 4) -- the caller's raw, pre-redaction submission,
                so two different secrets that both redact to the same placeholder don't
                collide into a false "duplicate". Defaults to `content` when not given.
            near_match: Whether a similar fact answers as well; see ``store_fact`` (#23881).

        Returns:
            Duplicate result dict if found, None otherwise
        """
        # Check for duplicates using unique_key if provided; the chunks of a document would all share it (#24057)
        if "unique_key" in metadata and not is_own_copy(metadata):
            existing = await self._find_fact_by_unique_key(metadata["unique_key"], metadata)
            if existing:
                logger.info("Duplicate detected via unique_key: %s", metadata["unique_key"])
                return {
                    "status": "duplicate",
                    "fact_id": existing["fact_id"],
                    "message": "Fact already exists with this unique key",
                }

        # Check for content duplicates (exact hash match); a source's own copy only against itself (#24057)
        lookup = self._find_own_text if is_own_copy(metadata) else self._find_existing_fact
        existing_id = await lookup(hash_content if hash_content is not None else content, metadata)
        if existing_id:
            logger.info("Duplicate content detected: %s", existing_id)
            await self._serve_again_if_superseded(existing_id)  # #22617: the sync re-uses it
            return {
                "status": "duplicate",
                "fact_id": existing_id,
                "message": "Fact with identical content already exists",
            }

        if not near_match or is_own_copy(metadata):
            return None
        # Issue #3788: Semantic similarity check against ChromaDB
        from autobot_shared.ssot_config import config as _cfg

        existing_meta = await self._find_duplicate(
            content,
            threshold=_cfg.cache.l2.kb_dedup_threshold,
            answers=lambda hit: self._near_duplicate_answers(hit, metadata),
        )
        if existing_meta:
            dup_id = existing_meta.get("fact_id") or existing_meta.get("id", "?")
            logger.info("Near-duplicate fact detected via semantic check: %s", dup_id)
            return {
                "status": "duplicate",
                "fact_id": dup_id,
                "message": "Near-duplicate fact already exists (semantic similarity)",
            }

        return None

    async def _answers_write(self, fact_id: str, existing: Dict[str, Any], new: Dict[str, Any]) -> bool:
        """Whether the stored fact may answer the write of *new* as a duplicate (#18122).

        A write in a person's write scope: only a fact that person may read, with no admin bypass -- except
        that an admin's write may carry no owner, and then an unshared one is also answered by a fact nobody owns
        (an entry an admin adds by hand has one, so it gets its own copy, #24012). Any
        other write is a system write: a shared fact; one with the owner and visibility it would write itself
        (a repeated sync or compile); or, when it would not be shared either and doesn't state both an owner and a
        visibility, one nobody owns or scopes (the stated owner could not read that one, #24012).
        """
        # Lazy: search_filters pulls the web stack in.
        from knowledge.search_filters import filter_for_user_id, filter_non_private_results, is_non_private

        caller = current_caller_write()
        hit = [{"id": fact_id, "metadata": existing}]
        unshared_and_unowned = is_unowned(existing) and not is_non_private(new)
        if caller and caller.user_id:
            if unshared_and_unowned and is_unowned(new) and is_admin_role(caller.role):
                return True
            return bool(await filter_for_user_id(hit, self, caller.user_id, caller.org_id))
        if _same_reach(existing, new) or filter_non_private_results(hit):
            return True
        return unshared_and_unowned and not (new.get("owner_id") and new.get("visibility"))

    async def _near_duplicate_answers(self, hit: Dict[str, Any], new: Dict[str, Any]) -> bool:
        """:meth:`_answers_write` for a vector hit: judged by the fact's record, else by the vector's metadata."""
        fact_id = hit.get("fact_id") or hit.get("id", "?")
        current = await self._read_fact_for_write(fact_id)
        return await self._answers_write(fact_id, current[1] if current else hit, new)

    async def _first_answering(self, fact_ids, new: Dict[str, Any]) -> tuple | None:
        """``(fact_id, data, metadata)`` of the first of *fact_ids* that may answer the write of *new*."""
        for fact_id in fact_ids:
            current = await self._read_fact_for_write(fact_id)
            if current is not None and await self._answers_write(fact_id, current[1], new):
                return fact_id, *current
        return None

    async def _find_fact_by_unique_key(self, unique_key: str, metadata: Dict[str, Any]) -> Dict[str, Any] | None:
        """The fact carrying *unique_key* that may answer the write of *metadata* (#18122).

        Args:
            unique_key: The unique key to search for (e.g., "machine:os:command:section")
            metadata: The new write's metadata; see :meth:`_answers_write`

        Returns:
            Dict with fact info if found, None otherwise
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        try:
            unique_key_name = "unique_key:man_page:%s" % unique_key
            indexed = decode_redis_value(await asyncio.to_thread(self.redis_client.get, unique_key_name))
            found = await self._first_answering([indexed] if indexed else [], metadata)
            if found is None:
                # #15663: the index is a projection, and it names one fact of possibly several. A missing or
                # unanswering entry does not mean this writer's copy was never ingested.
                found = await self._first_answering(await fact_store.fact_ids_for_unique_key(unique_key), metadata)
            if found is None:
                return None
            fact_id, decoded_data, fact_metadata = found
            return {"fact_id": fact_id, "content": decoded_data.get("content", ""), "metadata": fact_metadata}
        except Exception as e:
            logger.debug("Error finding fact by unique key: %s", e)
        return None

    async def _still_holds(self, fact_id: str, digest: str) -> bool:
        """Whether the text the index names *fact_id* for is still the fact's (#23881).

        The index is keyed by the text as it was sent, which is kept nowhere when it held a credential, so the entry
        of a replaced text can't always be removed (#17030). Answering from it would lose the text being stored.
        A fact without a row, or from before the hash was recorded, has nothing to compare with.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        row = await fact_store.load_fact(fact_id)
        return row is None or row["content_hash"] in (None, digest)

    async def _find_own_text(self, content: str, metadata: Dict[str, Any]) -> str | None:
        """The fact's own id when it already holds *content* as a source's own copy (#24057).

        One stored before copies were marked is written again in place, which marks it. So is the first chunk of a
        document that grew: it says how many chunks there are, which a later, shorter version has to know.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        fact_id = metadata["fact_id"]
        row = await fact_store.load_fact(fact_id)
        if row is None or row["content_hash"] != fact_dedup_key(content) or not is_own_copy(row["metadata"]):
            return None
        said, chunks = row["metadata"].get("chunk_count") or 0, metadata.get("chunk_count") or 0
        if metadata.get("chunk_index") == 0 and said < chunks:
            return None
        return fact_id if await self._answers_write(fact_id, row["metadata"], metadata) else None

    async def _find_existing_fact(self, content: str, metadata: Dict[str, Any]) -> str | None:
        """The id of a fact with identical content that may answer the write of *metadata* (#18122).

        Args:
            content: Fact content
            metadata: The new write's metadata; see :meth:`_answers_write`

        Returns:
            Existing fact_id if found, None otherwise
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        try:
            content_hash = fact_dedup_key(content)
            indexed = decode_redis_value(
                await asyncio.to_thread(self.redis_client.get, "content_hash:%s" % content_hash)
            )
            current = indexed and await self._still_holds(indexed, content_hash)
            found = await self._first_answering([indexed] if current else [], metadata)
            if found is not None and not is_own_copy(found[2]):
                return found[0]
            # #15663: the dedup index is a projection holding one id per hash. Ask the durable rows before
            # answering "no", which would store the content twice.
            for fact_id, row_metadata in await fact_store.facts_for_content_hash(content_hash):
                if not is_own_copy(row_metadata) and await self._answers_write(fact_id, row_metadata, metadata):
                    return fact_id
        except Exception as e:
            logger.debug("Error checking for existing fact: %s", e)
        return None

    async def _durable_update_or_adopt(
        self, fact_id: str, content: str, metadata: Dict[str, Any], *, hash_content: str | None = None
    ) -> bool:
        """Update the row, or write one if this fact predates it. ``False`` if deleted.

        No durable row was affected, and there are two ways to reach that. A fact
        created before #15663 never had a row written, so its update is the
        moment to adopt it. A fact deleted concurrently must not be resurrected —
        recreating its Redis and ChromaDB projections would leave copies with no
        fact behind them. The Redis key is what tells the two apart.

        Args:
            hash_content: raw, pre-redaction content for the durable content_hash
                column (#13708 round 4) -- see fact_store._row_values for why.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        if await fact_store.update_fact(fact_id, content, metadata, hash_content=hash_content):
            return True
        if not await asyncio.to_thread(self.redis_client.exists, "fact:%s" % fact_id):
            return False
        await fact_store.persist_fact(fact_id, content, metadata, hash_content=hash_content)
        return True

    async def _durable_delete(self, fact_id: str) -> tuple[bool, str | None]:
        """Remove the row and the hash. ``(False, ...)`` when neither held the fact.

        The second item is the ``category_id`` the hash held at the moment it was removed (``None`` if
        none), read in the same script as the DEL so a concurrent reassignment cannot slip between (#21984).

        Both returns matter. Redis DEL reports how many keys it removed and the
        durable delete whether a row was affected; if neither removed anything, a
        concurrent delete won the race and has already decremented the counters.
        Proceeding would decrement them a second time for one fact.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        durable_removed = await fact_store.delete_fact(fact_id)
        projection_removed, category_id = await take_fact_hash(self.redis_client, fact_id)
        return bool(durable_removed or projection_removed), category_id

    async def _record_vector_observation(self, fact_id: str) -> None:
        """Note on the durable row that ChromaDB was seen holding this vector.

        Issue #15663: an observation with a timestamp, never consulted to decide
        whether a vector exists. It answers "when did the two stores last agree",
        which is a question a flag pretending to be authority cannot answer.
        Best-effort — a missed stamp costs a reporting detail, not a vector.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        try:
            await fact_store.record_vector_seen(fact_id)
        except Exception as exc:  # noqa: BLE001 - reporting detail, never the write path
            logger.debug("Could not stamp vector_seen_at for fact %s: %s", fact_id, exc)

    async def adopt_legacy_facts(self) -> Dict[str, Any]:
        """Write a durable row for every fact that exists only as a Redis hash (#15663).

        The migration that created ``knowledge_facts`` creates it **empty**, and
        it cannot do otherwise: the migration gate installs no autobot packages
        and has no Redis connection. So on the first boot after this change every
        pre-existing fact is still Redis-only — exactly the state #12733 lost 43
        of them from — and a Postgres-driven rebuild would find nothing to
        rebuild. This is the direction that closes that window, and it runs at
        startup rather than living as a script nobody remembers to invoke.

        The guarantee: a fact that is Redis-only at boot N is durable when this
        returns ``success`` in boot N, with no manual step. ``incomplete`` names how
        many are not; they stay on Redis untouched and the next boot takes them up.

        Idempotent and safe to re-run. A fact whose row already exists is skipped,
        one query per ``AUTOBOT_FACT_SCAN_BATCH_SIZE`` facts (#15742), and what
        failed is tried once more at the end: one slow query costs its batch a
        second attempt, never the other batches.
        """
        fact_ids = await self._projected_fact_ids()
        adopted, already, failed = await self._adopt_missing(fact_ids)
        if failed:
            logger.warning("Adoption failed for %d facts; trying those once more", len(failed))
            more, also_already, failed = await self._adopt_missing(failed)
            adopted, already = adopted + more, already + also_already
        if adopted:
            logger.warning("Adopted %d Redis-only facts into knowledge_facts (#15663)", adopted)
        if failed:
            logger.error("%d facts could not be checked or adopted; the next start tries again", len(failed))
        elif not adopted:
            logger.info("No Redis-only facts to adopt; %d already durable", already)
        status = "incomplete" if failed else "success"
        return {"status": status, "adopted": adopted, "already_durable": already, "failed": len(failed)}

    async def _projected_fact_ids(self) -> list[str]:
        """The id of every ``fact:<id>`` hash. Raises when Redis cannot be read: unread is not "no facts"."""
        prefix = FACT_KEY_PATTERN.rstrip("*")
        scan = self.redis().scan_iter(match=FACT_KEY_PATTERN, count=FACT_SCAN_BATCH_SIZE)
        keys = fact_keys_only([decode_redis_value(key) async for key in scan])
        return list(dict.fromkeys(key.removeprefix(prefix) for key in keys))  # SCAN may return a key twice

    async def _adopt_missing(self, fact_ids: list[str]) -> tuple[int, int, list[str]]:
        """Adopt those of *fact_ids* without a durable row: ``(adopted, already durable, ids that failed)``."""
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        adopted, already, failed = 0, 0, []
        for start in range(0, len(fact_ids), FACT_SCAN_BATCH_SIZE):
            batch = fact_ids[start : start + FACT_SCAN_BATCH_SIZE]
            try:
                durable = await fact_store.existing_fact_ids(batch)
            except Exception as exc:  # noqa: BLE001 - this batch is retried and reported, the others still run
                logger.warning("Could not check %d facts for a durable row: %r", len(batch), exc)
                failed += batch
                continue
            already += len(durable)
            for fact_id in batch:
                if fact_id in durable:
                    continue
                try:
                    written = await self._adopt_one_fact(fact_id)
                    adopted += written is True
                    already += written is False
                except Exception as exc:  # noqa: BLE001 - as above, for one fact
                    # The id finds it; the kind of error is enough: a database error can quote the text it refused.
                    logger.warning("Could not adopt fact %s (%s); it stays on Redis", fact_id, type(exc).__name__)
                    failed.append(fact_id)
        return adopted, already, failed

    async def _adopt_one_fact(self, fact_id: str) -> bool | None:
        """Write the row of one Redis-only fact. ``False``: it has a row by now. ``None``: the fact is gone.

        Raises for a damaged hash (no content, or metadata that is not JSON). A row made from it would hide the
        damage for good, and without its metadata the fact would lose its owner.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        current = await self._read_fact_for_write(fact_id)
        if current is None:
            return None
        decoded, metadata = current
        json.loads(decoded.get("metadata") or "{}")  # the reader above answers {} for metadata it cannot parse
        return await fact_store.persist_fact(fact_id, decoded["content"], metadata, only_if_new=True)

    async def rebuild_fact_projections(self, batch_size: int = 500) -> Dict[str, Any]:
        """Rebuild every Redis projection from the durable rows (#15663 rule 2).

        This is the claim ``store_authority.py`` makes about knowledge facts,
        made executable: the ``fact:*`` hashes, the dedup and unique-key indexes,
        the session links and the ownership sets are all derivable from
        ``knowledge_facts``, so losing them costs a rebuild rather than the data.
        Had this existed in #12733, the 43 lost facts would have been one call
        away instead of gone.

        Idempotent — a fact already projected is simply rewritten.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        rebuilt = 0
        async for batch in fact_store.iter_facts(batch_size=batch_size):
            for fact in batch:
                await self._project_fact_to_redis(fact["fact_id"], fact["content"], fact["metadata"])
                rebuilt += 1
        self._schedule_bm25_refresh()
        logger.info("Rebuilt Redis projections for %d facts from knowledge_facts", rebuilt)
        return {"status": "success", "rebuilt": rebuilt}

    async def backfill_document_visibility(self, batch_size: int = 500) -> Dict[str, Any]:
        """Make every ownerless ingested document explicitly SYSTEM (#16693).

        A fact with no owner and no visibility grounds every user's chat today, and once
        #16664 scopes grounding it would ground no one's. Owner decision (2026-09-14):
        ingested documents keep that reach, now explicit and auditable, and every other
        ownerless fact stays private. :mod:`knowledge.ingestion_visibility` decides which.

        Only facts that migration 20260914_092 flagged at deploy are candidates. A fact
        stored later can't be promoted by imitating an ingestion marker, because new
        ingestion writes its visibility itself. Each change goes through :meth:`update_fact`,
        so the row, the Redis projection, ChromaDB and ``kb:system:facts`` move together.
        Each carries a ``visibility_backfill`` tag so it can be found and reversed. Every
        decided candidate loses its flag, so a later start revisits only failed updates.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        candidates = fact_store.backfill_candidates()
        found = await fact_store.count_facts(*candidates)
        logger.info("Visibility backfill (#16693): %d legacy facts have no owner and no visibility", found)
        tally: Dict[str, Counter] = defaultdict(Counter)
        async for batch in fact_store.iter_facts(batch_size=batch_size, where=candidates):
            decided = []
            for fact in batch:
                outcome, label = await self._backfill_one_document(fact["fact_id"], fact["metadata"])
                tally[outcome][label] += 1
                if outcome != "failed":
                    decided.append(fact["fact_id"])
            await fact_store.clear_backfill_candidates(decided)
        report = {"status": "success", "found": found, **{o: dict(tally[o]) for o in BACKFILL_OUTCOMES}}
        (logger.warning if tally["updated"] or tally["failed"] else logger.info)(
            "Visibility backfill (#16693): %s", report
        )
        return report

    async def _backfill_one_document(self, fact_id: str, row_metadata: Dict[str, Any]) -> tuple[str, str]:
        """Backfill one candidate. Returns ``(outcome, label)``; see :data:`BACKFILL_OUTCOMES`."""
        from knowledge.ingestion_visibility import BACKFILL_MARK, system_backfill_class

        kind = system_backfill_class(row_metadata)
        if kind is None:
            return "kept_private", provenance_label(row_metadata)
        # update_fact merges onto the copy it reads, not onto this row, so the copy is
        # checked too: drift between them must never make an owned or scoped fact SYSTEM.
        current = await self._read_fact_for_write(fact_id)
        if current is None or system_backfill_class(current[1]) != kind:
            return "skipped", kind
        result = await self.update_fact(fact_id, metadata=dict(BACKFILL_MARK), touch=False)  # no edit
        if result.get("search_stale"):
            logger.warning("Fact %s needs a metadata resync: backfill saved, vector rows not written", fact_id)
        return ("updated" if result.get("status") == "success" else "failed"), kind


def _same_reach(existing: Dict[str, Any], new: Dict[str, Any]) -> bool:
    """Whether both name one owner and one visibility, each stated, in one organisation (#18122)."""
    if not (new.get("owner_id") and new.get("visibility")):
        return False
    return all(existing.get(key) == new.get(key) for key in ("owner_id", "visibility", "organization_id"))


async def project_again_if_stored(kb: Any, fact_id: str, kept: Dict[str, Any] | None = None) -> bool:
    """Project the row of *fact_id*, with *kept* over its metadata, under its lock, and queue it; ``False``: no row."""
    from background_vectorization import PENDING_SET_KEY
    from knowledge import fact_store

    async def _project_stored_row(content: str, metadata: Dict[str, Any]) -> None:
        await kb._project_fact_to_redis(fact_id, content, {**metadata, **(kept or {})})
        await asyncio.to_thread(kb.redis_client.sadd, PENDING_SET_KEY, fact_id)

    return await fact_store.while_stored(fact_id, _project_stored_row)
