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
scope: it pulls SQLAlchemy, which the startup-import smoke environment does
not install, so a module-level import would break every importer of this
file rather than only the paths that actually touch the durable store.

Split out of ``facts.py`` rather than added to it: that module is a
grandfathered large file whose exemption freezes the size it was granted for
(#14236). The seam is real regardless — everything here is about the
relationship between the stores, not about what a fact is.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from typing import Any, Dict

from autobot_shared.content_digest import fact_dedup_key
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.category_quarantine import take_fact_hash
from knowledge.serving import STORE_CHROMA, clear_superseded, is_superseded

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

    async def _find_fact_by_unique_key(self, unique_key: str) -> Dict[str, Any] | None:
        """Find an existing fact by unique key (fast Redis SET lookup).

        Issue #315: Refactored to use helper for reduced nesting.

        Args:
            unique_key: The unique key to search for (e.g., "machine:os:command:section")

        Returns:
            Dict with fact info if found, None otherwise
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        try:
            unique_key_name = "unique_key:man_page:%s" % unique_key
            fact_id = await asyncio.to_thread(self.redis_client.get, unique_key_name)

            fact_id = decode_redis_value(fact_id)
            if not fact_id:
                # #15663: the index is a projection. A missing entry means the
                # projection is stale, not that the fact was never ingested --
                # and re-ingesting on that assumption is how duplicates appear.
                fact_id = await fact_store.fact_id_for_unique_key(unique_key)
            if not fact_id:
                return None

            current = await self._read_fact_for_write(fact_id)
            if current is None:
                return None
            decoded_data, fact_metadata = current
            return {
                "fact_id": fact_id,
                "content": decoded_data.get("content", ""),
                "metadata": fact_metadata,
            }
        except Exception as e:
            logger.debug("Error finding fact by unique key: %s", e)
        return None

    async def _find_existing_fact(self, content: str, metadata: Dict[str, Any]) -> str | None:
        """Check if a fact with identical content already exists.

        Args:
            content: Fact content
            metadata: Fact metadata (unused; kept for call-site compatibility)

        Returns:
            Existing fact_id if found, None otherwise
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        try:
            content_hash = fact_dedup_key(content)
            existing_id = await asyncio.to_thread(self.redis_client.get, "content_hash:%s" % content_hash)

            existing_id = decode_redis_value(existing_id)
            if existing_id:
                return existing_id

            # #15663: fall back to the durable row. The dedup index is a
            # projection, so its absence says nothing about whether the fact
            # exists -- and answering "no" would store the content twice.
            return await fact_store.fact_id_for_content_hash(content_hash)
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

        Idempotent and safe to re-run: a fact whose row already exists is
        skipped, so the second boot adopts nothing and costs one scan.
        """
        # Lazy: see the module docstring on why fact_store is not imported at module scope.
        from knowledge import fact_store

        adopted, already = 0, 0
        for fact_key in await self._scan_redis_keys_async("fact:*"):
            fact_id = fact_key.split(":", 1)[1] if ":" in fact_key else fact_key
            if await fact_store.load_fact(fact_id) is not None:
                already += 1
                continue
            current = await self._read_fact_for_write(fact_id)
            if current is None:
                continue
            decoded, metadata = current
            await fact_store.persist_fact(fact_id, decoded.get("content", ""), metadata)
            adopted += 1
        if adopted:
            logger.warning("Adopted %d Redis-only facts into knowledge_facts (#15663)", adopted)
        else:
            logger.info("No Redis-only facts to adopt; %d already durable", already)
        return {"status": "success", "adopted": adopted, "already_durable": already}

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
        report = {"status": "success", "found": found, **{o: dict(tally[o]) for o in _BACKFILL_OUTCOMES}}
        (logger.warning if tally["updated"] or tally["failed"] else logger.info)(
            "Visibility backfill (#16693): %s", report
        )
        return report

    async def _backfill_one_document(self, fact_id: str, row_metadata: Dict[str, Any]) -> tuple[str, str]:
        """Backfill one candidate. Returns ``(outcome, label)``; see :data:`_BACKFILL_OUTCOMES`."""
        from knowledge.ingestion_visibility import BACKFILL_MARK, system_backfill_class

        kind = system_backfill_class(row_metadata)
        if kind is None:
            return "kept_private", _provenance_label(row_metadata)
        # update_fact merges onto the copy it reads, not onto this row, so the copy is
        # checked too: drift between them must never make an owned or scoped fact SYSTEM.
        current = await self._read_fact_for_write(fact_id)
        if current is None or system_backfill_class(current[1]) != kind:
            return "skipped", kind
        result = await self.update_fact(fact_id, metadata=dict(BACKFILL_MARK))
        if result.get("search_stale"):
            logger.warning("Fact %s needs a metadata resync: backfill saved, vector rows not written", fact_id)
        return ("updated" if result.get("status") == "success" else "failed"), kind


#: What the backfill did with a candidate. ``updated`` and ``failed`` count by ingestion
#: class. ``kept_private`` counts by ``source_type/category``, as the owner asked on #16693.
#: ``skipped`` is a fact that vanished, or whose Redis copy no longer qualifies.
_BACKFILL_OUTCOMES = ("updated", "failed", "skipped", "kept_private")


def _provenance_label(metadata: Dict[str, Any]) -> str:
    """``source_type/category`` for the backfill report."""
    return f"{metadata.get('source_type') or '-'}/{metadata.get('category') or '-'}"
