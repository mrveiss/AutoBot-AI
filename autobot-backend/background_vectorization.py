# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Background Vectorization Service

Automatically vectorizes new facts in the background without blocking operations.
Uses FastAPI background tasks and periodic checks.

Issue #285: Integrated with Embedding Pattern Analyzer for cost tracking.
"""

import asyncio
import threading
import time
from datetime import datetime, timezone

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.embedding_model import active_embedding_model
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.fact_key_families import fact_keys_only
from autobot_shared.logging_manager import get_logger
from autobot_shared.missing_dep import MissingDep as _MissingDep
from autobot_shared.redis_utils import HSET_IF_EXISTS_LUA, decode_redis_value
from autobot_shared.token_count import estimate_nonzero
from constants.threshold_constants import TimingConstants
from knowledge.vector_membership import vectorized_ids

# Redis set holding fact ids that still need (re)vectorization (#11296). The
# reconciler reads only this set on the hot loop instead of SCANning every
# fact:* key each cycle, so a KB with N facts pays O(pending) instead of O(N)
# when nothing is pending. A periodic full fact:* scan re-seeds the set as a
# safety net (catches inline-vectorization failures + externally-added facts).
PENDING_SET_KEY = "kb:vectorize:pending"

# Run the full fact:* safety-net reconcile every Nth cycle (default 12 → hourly
# at the 5-minute check_interval). Env-tunable; never hard-coded per cadence.
FULL_SCAN_EVERY_N_CYCLES = env_int_clamped("KB_VECTORIZE_FULL_SCAN_EVERY_N_CYCLES", 12, min_v=1)

# How often the reconciler wakes. Env-backed rather than a literal (#17548): the
# cadence that suits a KB with a handful of facts is not the one that suits a large
# one, and a constant in __init__ cannot be tuned per deployment. Floored at 30s so a
# misconfiguration cannot turn the reconciler into a busy loop against Redis.
CHECK_INTERVAL_SECONDS = env_int_clamped("AUTOBOT_KB_VECTORIZE_CHECK_INTERVAL_SECONDS", 300, min_v=30)

# Embedding analytics integration (Issue #285)
try:
    from api.analytics_embedding_patterns import (
        EmbeddingUsageRequest,
        get_embedding_analyzer,
    )

    EMBEDDING_ANALYTICS_AVAILABLE = True
except ImportError as _e:
    EMBEDDING_ANALYTICS_AVAILABLE = False
    EmbeddingUsageRequest = _MissingDep("EmbeddingUsageRequest", _e)  # type: ignore[assignment]
    logger = get_logger(__name__)
    logger.debug("Embedding analytics not available - usage tracking disabled")

logger = get_logger(__name__)


class BackgroundVectorizer:
    """Background service for automatic fact vectorization"""

    def __init__(self):
        """Initialize background vectorizer with default settings."""
        self.is_running = False
        self.last_run: datetime | None = None
        self.check_interval = CHECK_INTERVAL_SECONDS
        self.batch_size = 50
        self.batch_delay = 0.5
        # Cycle counter drives the periodic full fact:* safety-net scan (#11296).
        self._cycle_count = 0
        # #17548: written every cycle, so 'found nothing' and 'never ran' differ.
        self._checks_run = 0
        self.last_check_at: datetime | None = None
        # Embedding model used (from config or default)
        self.embedding_model = active_embedding_model()

    async def _track_embedding_usage(
        self,
        document_count: int,
        token_count: int,
        processing_time: float,
        success: bool,
        batch_size: int,
    ):
        """Track embedding usage for analytics (Issue #285)."""
        if not EMBEDDING_ANALYTICS_AVAILABLE:
            return

        try:
            analyzer = get_embedding_analyzer()
            request = EmbeddingUsageRequest(
                operation_type="batch_vectorization",
                model=self.embedding_model,
                provider="ollama",  # the batch embeds on the NPU worker or Ollama, whatever LlamaIndex is set to
                token_count=token_count,
                document_count=document_count,
                batch_size=batch_size,
                processing_time=processing_time,
                success=success,
                source="background_vectorizer",
            )
            # Fire-and-forget async tracking
            fire_and_forget(analyzer.record_usage(request), name="embedding-usage-tracking")
        except Exception as e:
            logger.debug("Embedding usage tracking failed (non-critical): %s", e)

    def _decode_bytes(self, value: bytes, default: str = "") -> str:
        """Decoded text of *value*; *default* for ``None`` and other empty non-bytes values (#336)."""
        return str(decode_redis_value(value)) if value or value == b"" else default

    async def _get_vectorization_status(self, kb, batch: list) -> list | None:
        """Which facts in *batch* ChromaDB actually holds a vector for (#15663).

        Issue #336 extracted this helper; it read ``vectorization_status`` off the
        Redis hash, which is a claim about ChromaDB written beside the fact. The
        reconciler exists to repair drift between those two stores, so trusting
        that flag defeated it exactly when it was needed: a fact whose vector was
        lost but whose stamp survived read as ``completed`` and was skipped
        forever. That is the #12733 symptom in the one component meant to fix it.

        Returns the vectorized ids, or ``None`` when the vector store cannot be
        reached — a "don't know", not "none of them".
        """
        return await vectorized_ids(kb, [self._fact_id(key) for key in batch])

    def _filter_pending_facts(self, batch: list, vectorized: set | None) -> tuple:
        """Split *batch* into what needs embedding and what ChromaDB already has.

        Returns (facts_to_process, skipped_count, completed_keys). completed_keys
        lets the reconciler SREM already-embedded facts from the pending set (#11296).

        #15663: an unreachable vector store (``vectorized is None``) processes the
        whole batch. Re-embedding a fact that turns out to have a vector costs an
        embedding; skipping one that has none loses it from search indefinitely.
        """
        if vectorized is None:
            return list(batch), 0, []
        facts_to_process = []
        completed_keys = []
        for fact_key in batch:
            if self._fact_id(fact_key) in vectorized:
                completed_keys.append(fact_key)
                continue
            facts_to_process.append(fact_key)
        return facts_to_process, len(completed_keys), completed_keys

    @staticmethod
    def _fact_id(fact_key: str) -> str:
        """The fact id of a ``fact:<id>`` key; ids may hold ``:``, so only the prefix goes (#11296, #21522)."""
        return fact_key.removeprefix("fact:")

    async def _sync_pending_set(self, kb, to_add: list, to_remove: list) -> None:
        """Keep the pending set tight: SADD facts needing work, SREM completed (#11296)."""
        add_ids = [self._fact_id(k) for k in to_add]
        remove_ids = [self._fact_id(k) for k in to_remove]
        if not add_ids and not remove_ids:
            return
        try:
            async with kb.redis().pipeline() as pipe:
                if add_ids:
                    await pipe.sadd(PENDING_SET_KEY, *add_ids)
                if remove_ids:
                    await pipe.srem(PENDING_SET_KEY, *remove_ids)
                await pipe.execute()
        except Exception as e:
            logger.debug("Pending-set sync failed (non-critical): %s", e)

    async def _scan_pending_set(self, kb) -> list:
        """Read the pending fact ids and rebuild their ``fact:<id>`` keys (#11296)."""
        try:
            ids = await kb.redis().smembers(PENDING_SET_KEY)
        except Exception as e:
            logger.debug("Pending-set read failed, treating as empty: %s", e)
            return []
        return ["fact:%s" % self._decode_bytes(i) for i in ids]

    async def _fetch_fact_data(self, kb, facts_to_process: list) -> list:
        """Batch fetch fact data (Issue #336 - extracted helper)."""
        if not facts_to_process:
            return []
        async with kb.redis().pipeline() as pipe:
            for fact_key in facts_to_process:
                await pipe.hgetall(fact_key)
            return await pipe.execute()

    def _extract_fact_content(self, fact_data: dict) -> tuple:
        """Extract content and metadata from fact data (Issue #336 - extracted helper)."""
        import json

        # kb.redis() is the shared decode_responses=True client, so hgetall yields
        # str field names. Probing with bytes literals always missed, so every fact
        # was vectorized as an empty Document and then marked completed (#13274).
        content_raw = fact_data.get("content", "")
        content = self._decode_bytes(content_raw)
        metadata_raw = fact_data.get("metadata", "{}")
        metadata = json.loads(self._decode_bytes(metadata_raw, "{}"))
        return content, metadata

    async def _mark_vectorization_complete(self, kb, fact_key: str) -> None:
        """Mark fact as vectorized (Issue #336 - extracted helper)."""
        try:
            done_at = datetime.now(tz=timezone.utc).isoformat()
            fields = ("vectorization_status", "completed", "vectorized_at", done_at)
            await kb.redis().eval(HSET_IF_EXISTS_LUA, 1, fact_key, *fields)  # not on a fact deleted meanwhile
            # Drop it from the pending set — no longer needs reconciling (#11296).
            await kb.redis().srem(PENDING_SET_KEY, self._fact_id(fact_key))
        except Exception as e:
            logger.debug("Status update failed (non-critical): %s", e)

    async def _settle_empty_fact(self, kb, fact_key: str) -> dict:
        """The id of a fact read as empty leaves the pending set only when EXISTS confirms it is absent (#21522).

        A failed read raises here or in the fetch, so it is never taken for an absent fact.
        """
        result = {"success": False, "tokens": 0}
        if await kb.redis().exists(fact_key) != 0:
            logger.warning("Fact %s read as empty but is not absent: left pending", fact_key)
            return result
        await kb.redis().srem(PENDING_SET_KEY, self._fact_id(fact_key))
        logger.info("Fact %s does not exist: removed from the pending set", fact_key)
        result["missing"] = True
        return result

    async def _vectorize_single_fact(self, kb, fact_key: str, fact_data: dict) -> dict:
        """Vectorize a single fact (Issue #336 - extracted helper)."""
        result = {"success": False, "tokens": 0}

        if not fact_data:
            return await self._settle_empty_fact(kb, fact_key)

        content, _metadata = self._extract_fact_content(fact_data)
        fact_id = self._fact_id(fact_key)

        # #20007: vector_index is never built (KB init skips it), so this always failed. The KB's own path
        # embeds with the bound model and writes to the bound store, and it reports a failure it recorded.
        outcome = await kb.vectorize_existing_fact(fact_id)
        if outcome.get("status") == "success":
            result["success"] = True
            result["tokens"] = estimate_nonzero(content)
            logger.debug("Vectorized fact %s", fact_id)
            await self._mark_vectorization_complete(kb, fact_key)
        else:
            logger.error("Failed to vectorize %s: %s", fact_id, outcome.get("message"))

        return result

    async def _embedding_backend_answers(self, kb) -> bool:
        """One short embedding, no retries: did the backend fail, or only that fact?

        A backend slower than the embedding call's own timeout reads as down, by design: the pass
        stops and the remaining facts stay pending for the next one (#20076).
        """
        from knowledge.embedding_space_binding import current_space
        from knowledge.facts import _generate_embedding_with_npu_fallback

        try:
            space = await current_space(kb)
            return bool(await _generate_embedding_with_npu_fallback("ping", max_attempts=1, model_name=space.model))
        except Exception as e:
            logger.warning("Embedding backend probe failed: %s", type(e).__name__)
            return False

    async def _process_batch(self, kb, batch: list) -> dict:
        """Process a batch of facts (Issue #336 - extracted helper)."""
        batch_start_time = time.time()
        stats = {"success": 0, "skipped": 0, "missing": 0, "failed": 0, "tokens": 0}

        vectorized = await self._get_vectorization_status(kb, batch)
        facts_to_process, already_skipped, completed_keys = self._filter_pending_facts(batch, vectorized)
        stats["skipped"] += already_skipped

        # Pending-set maintenance (#11296): mark still-pending facts, drop the
        # already-completed ones (their status will only revert on failure, which
        # leaves them SADDed via facts_to_process next cycle).
        await self._sync_pending_set(kb, to_add=facts_to_process, to_remove=completed_keys)

        all_fact_data = await self._fetch_fact_data(kb, facts_to_process)

        for fact_key, fact_data in zip(facts_to_process, all_fact_data):
            try:
                result = await self._vectorize_single_fact(kb, fact_key, fact_data)
                if result["success"]:
                    stats["success"] += 1
                    stats["tokens"] += result["tokens"]
                    continue
                if result.get("missing"):
                    stats["missing"] += 1
                    continue
                stats["failed"] += 1
            except Exception as e:
                stats["failed"] += 1
                logger.error("Error vectorizing fact %s: %s", fact_key, e)
            # #20019: a downed backend fails every fact, each after its retries. A fact that fails alone must
            # not end the pass, or a few at the head of the queue would starve everything behind them.
            if not await self._embedding_backend_answers(kb):
                logger.warning("Embedding backend is not answering: stopping this pass; the rest stay pending")
                stats["stopped"] = True
                break

        stats["processing_time"] = time.time() - batch_start_time
        return stats

    async def vectorize_pending_facts(self, kb):
        """Background task to vectorize all pending facts"""
        if self.is_running:
            logger.info("Vectorization already running, skipping...")
            return

        try:
            self.is_running = True
            self.last_run = datetime.now(tz=timezone.utc)
            self._cycle_count += 1

            # Full fact:* scan on the first cycle and every Nth cycle thereafter
            # (safety net); otherwise reconcile only the pending set (#11296).
            full_scan = self._cycle_count == 1 or self._cycle_count % FULL_SCAN_EVERY_N_CYCLES == 0
            if full_scan:
                logger.info("Starting background vectorization (full fact:* reconcile)...")
                fact_keys = fact_keys_only(await kb._scan_redis_keys_async("fact:*"))  # hashes only (#21522)
            else:
                logger.info("Starting background vectorization (pending-set reconcile)...")
                fact_keys = await self._scan_pending_set(kb)

            if not fact_keys:
                logger.info("No pending facts for vectorization")
                return

            total_batches = (len(fact_keys) + self.batch_size - 1) // self.batch_size
            logger.info("Processing %s facts in %s batches", len(fact_keys), total_batches)

            total_stats = {"success": 0, "skipped": 0, "missing": 0, "failed": 0, "tokens": 0}

            for batch_num in range(total_batches):
                start_idx = batch_num * self.batch_size
                end_idx = min(start_idx + self.batch_size, len(fact_keys))
                batch = fact_keys[start_idx:end_idx]

                batch_stats = await self._process_batch(kb, batch)
                total_stats["success"] += batch_stats["success"]
                total_stats["skipped"] += batch_stats["skipped"]
                total_stats["missing"] += batch_stats.get("missing", 0)
                total_stats["failed"] += batch_stats["failed"]
                total_stats["tokens"] += batch_stats["tokens"]

                if batch_stats["success"] > 0:
                    await self._track_embedding_usage(
                        document_count=batch_stats["success"],
                        token_count=batch_stats["tokens"],
                        processing_time=batch_stats["processing_time"],
                        success=True,
                        batch_size=len(batch),
                    )

                if batch_stats.get("stopped"):
                    break
                if batch_num < total_batches - 1:
                    await asyncio.sleep(self.batch_delay)

            logger.info(
                f"Background vectorization complete: {total_stats['success']} vectorized, "
                f"{total_stats['skipped']} skipped, {total_stats['missing']} missing, "
                f"{total_stats['failed']} failed, "
                f"{total_stats['tokens']} tokens processed"
            )

        except Exception as e:
            logger.error("Background vectorization error: %s", e)
        finally:
            self.is_running = False

    async def periodic_check(self, kb):
        """Reconcile missing vector projections, for ever, on a fixed cadence (#17548).

        ``store_authority`` declares that ChromaDB vectors are a rebuildable projection
        of ``knowledge_facts`` and that *this* is what rebuilds them. Until #17548 the
        loop existed with no caller, so the reconciling half of that contract only ran
        when a human hit an endpoint and a vector lost between requests stayed lost.

        **Every cycle leaves a record.** ``_checks_run`` and ``last_check_at`` are
        written whether or not there was anything to do, and the outcome is logged by
        name. A reconciler that logs only when it finds work is indistinguishable from
        one that is not running at all -- which is precisely how the missing caller went
        unnoticed, and the same failure this would reintroduce one level down.
        """
        while True:
            try:
                # Sleep first: the KB is still initialising when the task is created,
                # and a reconcile against a half-open store is noise, not safety.
                await asyncio.sleep(self.check_interval)
                self._checks_run += 1
                self.last_check_at = datetime.now(tz=timezone.utc)

                if self.is_running:
                    logger.info(
                        "KB vector reconcile #%d: skipped, a vectorization pass is already running",
                        self._checks_run,
                    )
                    continue

                # total_seconds(), not .seconds: the latter is the sub-day component, so
                # a last_run a little over 24h old reports a handful of seconds and the
                # reconcile is skipped exactly when it is most overdue.
                since = (datetime.now(tz=timezone.utc) - self.last_run).total_seconds() if self.last_run else None
                if since is not None and since < self.check_interval:
                    logger.info(
                        "KB vector reconcile #%d: skipped, last pass was %.0fs ago (interval %ds)",
                        self._checks_run,
                        since,
                        self.check_interval,
                    )
                    continue

                logger.info("KB vector reconcile #%d: scanning for unvectorized facts", self._checks_run)
                await self.vectorize_pending_facts(kb)
                logger.info("KB vector reconcile #%d: pass complete", self._checks_run)

            except Exception as e:
                logger.error("KB vector reconcile #%d error: %s", self._checks_run, e)
                # Error recovery delay before retry
                await asyncio.sleep(TimingConstants.STANDARD_TIMEOUT)


# Global instance (thread-safe)

_background_vectorizer: BackgroundVectorizer | None = None
_background_vectorizer_lock = threading.Lock()


def get_background_vectorizer() -> BackgroundVectorizer:
    """Get or create the global background vectorizer (thread-safe).

    This used to call the ``None`` global instead of constructing it, so both
    production entrypoints — starting a reconcile run and reading its status —
    raised ``TypeError: 'NoneType' object is not callable``. That left
    ``kb:vectorize:pending`` with no consumer that could be started, voiding the
    retry contract #12312 established and the recovery path the #13277 repair
    tool falls back to when a fact cannot be rebuilt.
    """
    global _background_vectorizer
    with _background_vectorizer_lock:
        if _background_vectorizer is None:
            _background_vectorizer = BackgroundVectorizer()
        return _background_vectorizer
