#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Semantic Query Cache — cosine similarity matching for LLM response reuse.

Instead of exact-match hashing, this cache embeds each query and searches
a ChromaDB collection for semantically similar past queries. When a match
exceeds the configured similarity threshold (default 0.95), the cached
LLM response is returned from Redis without invoking the full RAG pipeline.

Issue: #1372

Architecture:
  ChromaDB collection ``semantic_query_cache``
    ├─ id: uuid
    ├─ embedding: query vector
    └─ metadata: {response_key, model, timestamp, query_text_hash}

  Redis L2 (database "cache")
    └─ sem_cache:<uuid> → JSON-serialised response payload
"""

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.singleton_factory import async_lazy_singleton
from autobot_shared.ssot_config import config
from utils.async_initializable import AsyncInitializable
from utils.chroma_paging import METADATA_PAGE_SIZE, fold_pages

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_DEFAULT_SIMILARITY_THRESHOLD = config.cache.l2.semantic_cache_threshold
_DEFAULT_MAX_COLLECTION_SIZE = config.cache.l1.semantic_cache_max_size
_DEFAULT_RESPONSE_TTL = config.cache.l2.semantic_cache
_COLLECTION_NAME = "semantic_query_cache"
_REDIS_KEY_PREFIX = "sem_cache:"
_REDIS_DATABASE = "cache"
#: ChromaDB ids deleted per call while clearing the cache.
CLEAR_BATCH = env_int_clamped("AUTOBOT_SEMANTIC_CACHE_CLEAR_BATCH", 500, 1, 10000)
_SCOPE_FIELD = "scope"  # ChromaDB metadata key holding the visibility scope of an entry (#16664)


async def delete_chroma_entry(collection, entry_id: str) -> None:
    """Remove a stale entry from a ChromaDB cache collection (shared with the topic retrieval cache)."""
    try:
        await collection.delete(ids=[entry_id])
    except Exception as exc:
        logger.debug("ChromaDB delete failed for %s: %s", entry_id, exc)


@dataclass
class SemanticCacheConfig:
    """Runtime-tunable knobs for the semantic query cache."""

    similarity_threshold: float = _DEFAULT_SIMILARITY_THRESHOLD
    max_collection_size: int = _DEFAULT_MAX_COLLECTION_SIZE
    response_ttl: int = _DEFAULT_RESPONSE_TTL
    enabled: bool = True


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class SemanticCacheEntry:
    """A cached response looked up via semantic similarity."""

    response_text: str
    model: str
    original_query: str
    similarity_score: float
    cached_at: float
    metadata: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Main service
# ---------------------------------------------------------------------------


class SemanticQueryCache(AsyncInitializable):
    """Embedding-based query cache backed by ChromaDB + Redis.

    Lifecycle:
        cache = SemanticQueryCache()
        await cache.initialize()
        hit = await cache.lookup(query_text, scope=scope)
        if hit is None:
            response = <run full pipeline>
            await cache.store(query_text, response, model, scope=scope)

    ``scope`` is the caller's visibility scope key (``services.rag_visibility.cache_scope``).
    Entries are written under it and looked up only inside it, so one scope never reads
    another scope's cached response (#16664).
    """

    def __init__(
        self,
        cache_config: SemanticCacheConfig | None = None,
    ) -> None:
        super().__init__(component_name="semantic_query_cache")
        self._config = cache_config or SemanticCacheConfig()
        self._collection = None

        # Metrics
        self._hits = 0
        self._misses = 0
        self._stores = 0
        self._errors = 0

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------

    async def _initialize_impl(self) -> bool:
        """Create / open the ChromaDB collection."""
        collection = await self._get_or_create_collection()
        if collection is None:
            self._errors += 1
            return False
        self._collection = collection
        logger.info(
            "SemanticQueryCache initialised (threshold=%.2f, max_size=%d)",
            self._config.similarity_threshold,
            self._config.max_collection_size,
        )
        return True

    async def _get_or_create_collection(self):
        """Open or create the ChromaDB collection."""
        from knowledge.backends import get_async_default_client

        client = await get_async_default_client()
        if client is None:
            logger.warning("ChromaDB async client unavailable")
            return None

        collection = await client.get_or_create_collection(
            name=_COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
        return collection

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    def _evaluate_similarity(self, results: Dict, query: str) -> tuple | None:
        """Evaluate ChromaDB query result for similarity match. Ref: #1372.

        Returns:
            (similarity, metadata, entry_id) tuple on match, None otherwise.
        """
        if not results or not results.get("ids") or not results["ids"][0]:
            self._misses += 1
            return None

        distance = results["distances"][0][0]
        similarity = 1.0 - distance

        if similarity < self._config.similarity_threshold:
            self._misses += 1
            logger.debug(
                "Semantic cache near-miss (%.3f < %.3f) for: %s...",
                similarity,
                self._config.similarity_threshold,
                query[:60],
            )
            return None

        meta = results["metadatas"][0][0]
        entry_id = results["ids"][0][0]
        return similarity, meta, entry_id

    async def _resolve_cache_hit(
        self, similarity: float, meta: Dict, entry_id: str, query: str
    ) -> SemanticCacheEntry | None:
        """Fetch Redis payload and build cache entry. Ref: #1372."""
        response_key = meta.get("response_key", "")
        if not response_key:
            self._misses += 1
            return None

        payload = await self._fetch_response(response_key)
        if payload is None:
            await self._delete_entry(entry_id)
            self._misses += 1
            return None

        self._hits += 1
        logger.info(
            "Semantic cache HIT (sim=%.3f) for: %s...",
            similarity,
            query[:60],
        )
        return SemanticCacheEntry(
            response_text=payload.get("response_text", ""),
            model=payload.get("model", ""),
            original_query=payload.get("original_query", ""),
            similarity_score=similarity,
            cached_at=payload.get("cached_at", 0.0),
            metadata=payload.get("metadata", {}),
        )

    async def lookup(
        self,
        query: str,
        embedding: List[float] | None = None,
        *,
        scope: str,
    ) -> SemanticCacheEntry | None:
        """Search for a semantically similar cached query inside *scope*.

        Args:
            query: The user query text.
            embedding: Pre-computed embedding (if available).
            scope: Visibility scope key; only entries stored under it can match (#16664).

        Returns:
            A ``SemanticCacheEntry`` on hit, or *None* on miss.
        """
        if not self._config.enabled or not self._initialized:
            return None

        try:
            if embedding is None:
                embedding = await self._embed(query)
                if embedding is None:
                    return None

            results = await self._collection.query(
                query_embeddings=[embedding],
                n_results=1,
                where={_SCOPE_FIELD: scope},
                include=["metadatas", "distances"],
            )

            match = self._evaluate_similarity(results, query)
            if match is None:
                return None

            similarity, meta, entry_id = match
            return await self._resolve_cache_hit(similarity, meta, entry_id, query)
        except Exception as exc:
            self._errors += 1
            logger.warning("Semantic cache lookup error: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Store
    # ------------------------------------------------------------------

    async def _persist_entry(
        self,
        query: str,
        response_text: str,
        model: str,
        embedding: List[float],
        metadata: Dict[str, Any] | None,
        scope: str,
    ) -> bool:
        """Write entry to Redis + ChromaDB. Ref: #1372."""
        entry_id = str(uuid.uuid4())
        response_key = f"{_REDIS_KEY_PREFIX}{entry_id}"
        now = time.time()

        payload = {
            "response_text": response_text,
            "model": model,
            "original_query": query,
            "cached_at": now,
            "metadata": metadata or {},
        }

        if not await self._store_response(response_key, payload):
            return False

        query_hash = hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]
        await self._collection.add(
            ids=[entry_id],
            embeddings=[embedding],
            metadatas=[
                {
                    "response_key": response_key,
                    "model": model,
                    "cached_at": now,
                    "query_hash": query_hash,
                    _SCOPE_FIELD: scope,
                }
            ],
        )
        return True

    async def store(
        self,
        query: str,
        response_text: str,
        model: str,
        embedding: List[float] | None = None,
        metadata: Dict[str, Any] | None = None,
        *,
        scope: str,
    ) -> bool:
        """Cache a query-response pair for future semantic matching inside *scope* (#16664).

        Returns:
            *True* on success, *False* otherwise.
        """
        if not self._config.enabled or not self._initialized:
            return False

        try:
            if embedding is None:
                embedding = await self._embed(query)
                if embedding is None:
                    return False

            success = await self._persist_entry(query, response_text, model, embedding, metadata, scope)
            if not success:
                return False

            self._stores += 1
            await self._maybe_evict()
            logger.debug(
                "Semantic cache STORE: %s (model=%s)",
                query[:60],
                model,
            )
            return True

        except Exception as exc:
            self._errors += 1
            logger.warning("Semantic cache store error: %s", exc)
            return False

    # ------------------------------------------------------------------
    # Redis helpers
    # ------------------------------------------------------------------

    async def _fetch_response(self, key: str) -> Dict | None:
        """Fetch cached response payload from Redis."""
        try:
            client = await get_async_redis_client(database=_REDIS_DATABASE)
            if client is None:
                return None
            raw = await client.get(key)
            if raw is None:
                return None
            return json.loads(decode_redis_value(raw))
        except Exception as exc:
            logger.debug("Redis fetch failed for %s: %s", key, exc)
            return None

    async def _store_response(self, key: str, payload: Dict) -> bool:
        """Persist response payload in Redis with TTL."""
        try:
            client = await get_async_redis_client(database=_REDIS_DATABASE)
            if client is None:
                return False
            await client.set(
                key,
                json.dumps(payload, default=str),
                ex=self._config.response_ttl,
            )
            return True
        except Exception as exc:
            logger.debug("Redis store failed for %s: %s", key, exc)
            return False

    # ------------------------------------------------------------------
    # ChromaDB helpers
    # ------------------------------------------------------------------

    async def _delete_entry(self, entry_id: str) -> None:
        """Remove a stale entry from ChromaDB."""
        await delete_chroma_entry(self._collection, entry_id)

    async def _maybe_evict(self) -> None:
        """Evict oldest entries when collection exceeds max size."""
        try:
            count = await self._collection.count()
            if count <= self._config.max_collection_size:
                return

            excess = count - self._config.max_collection_size + 100
            results = await self._collection.get(
                limit=excess,
                include=["metadatas"],
            )
            if results and results.get("ids"):
                ids_to_delete = results["ids"]

                # Clean up Redis keys
                for meta in results.get("metadatas", []):
                    rkey = meta.get("response_key", "")
                    if rkey:
                        try:
                            client = await get_async_redis_client(
                                database=_REDIS_DATABASE,
                            )
                            if client:
                                await client.delete(rkey)
                        except Exception:
                            pass

                await self._collection.delete(ids=ids_to_delete)
                logger.info(
                    "Semantic cache evicted %d entries " "(collection size was %d)",
                    len(ids_to_delete),
                    count,
                )
        except Exception as exc:
            logger.debug("Semantic cache eviction error: %s", exc)

    # ------------------------------------------------------------------
    # Embedding
    # ------------------------------------------------------------------

    @staticmethod
    async def _embed(text: str) -> List[float] | None:
        """Generate embedding for a query string."""
        try:
            from knowledge.facts import _generate_embedding_with_npu_fallback

            return await _generate_embedding_with_npu_fallback(text)
        except Exception as exc:
            logger.warning("Embedding generation failed: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Management
    # ------------------------------------------------------------------

    async def _collect_entries(self) -> tuple[List[str], List[str]]:
        """Page the collection once, keeping only each entry's id and Redis response key (#23426)."""
        ids: List[str] = []
        response_keys: List[str] = []

        def _fold(_acc: None, page: Dict[str, Any]) -> None:
            ids.extend(page.get("ids") or [])
            for meta in page.get("metadatas") or []:
                if (meta or {}).get("response_key"):
                    response_keys.append(meta["response_key"])

        await fold_pages(
            self._collection.get, page_size=METADATA_PAGE_SIZE, fold=_fold, initial=None, include=["metadatas"]
        )
        return ids, response_keys

    async def _purge(self, counts: Dict[str, int]) -> None:
        """Delete every entry: Redis keys, then ChromaDB ids in ``CLEAR_BATCH`` slices; ``counts`` tallies progress."""
        ids, response_keys = await self._collect_entries()
        if not ids:
            return
        client = await get_async_redis_client(database=_REDIS_DATABASE)
        if client:
            for rkey in response_keys:
                counts["redis_deleted"] += await client.delete(rkey)
        for start in range(0, len(ids), CLEAR_BATCH):
            batch = ids[start : start + CLEAR_BATCH]
            await self._collection.delete(ids=batch)
            counts["chromadb_deleted"] += len(batch)

    async def clear(self) -> Dict[str, int]:
        """Wipe all entries from both ChromaDB and Redis."""
        counts = {"chromadb_deleted": 0, "redis_deleted": 0}
        try:
            if self._collection:
                await self._purge(counts)
        except Exception as exc:
            logger.error("Semantic cache clear error: %s", exc)

        self._hits = 0
        self._misses = 0
        self._stores = 0
        self._errors = 0

        logger.info(
            "Semantic cache cleared: %d ChromaDB, %d Redis entries",
            counts["chromadb_deleted"],
            counts["redis_deleted"],
        )
        return counts

    def get_stats(self) -> Dict[str, Any]:
        """Return cache performance metrics."""
        total = self._hits + self._misses
        hit_rate = (self._hits / total * 100) if total > 0 else 0.0

        return {
            "enabled": self._config.enabled,
            "initialized": self._initialized,
            "hits": self._hits,
            "misses": self._misses,
            "stores": self._stores,
            "errors": self._errors,
            "hit_rate": round(hit_rate, 2),
            "similarity_threshold": self._config.similarity_threshold,
            "max_collection_size": self._config.max_collection_size,
            "response_ttl": self._config.response_ttl,
        }

    def update_config(
        self,
        similarity_threshold: float | None = None,
        max_collection_size: int | None = None,
        response_ttl: int | None = None,
        enabled: bool | None = None,
    ) -> Dict[str, Any]:
        """Update cache configuration at runtime."""
        if similarity_threshold is not None:
            if not 0.5 <= similarity_threshold <= 1.0:
                raise ValueError("similarity_threshold must be between 0.5 and 1.0")
            self._config.similarity_threshold = similarity_threshold
        if max_collection_size is not None:
            self._config.max_collection_size = max_collection_size
        if response_ttl is not None:
            self._config.response_ttl = response_ttl
        if enabled is not None:
            self._config.enabled = enabled

        logger.info("Semantic cache config updated: %s", self._config)
        return self.get_stats()


# ---------------------------------------------------------------------------
# Global singleton
# ---------------------------------------------------------------------------


async def _build_semantic_query_cache() -> SemanticQueryCache:
    """The cache once its setup was tried, kept even without its collection (a choice, #24257).

    Without Chroma it is degraded by design: every lookup is a miss, the management routes still
    answer, and no query repeats a connect that just failed.
    """
    cache = SemanticQueryCache()
    await cache.initialize()
    return cache


get_semantic_query_cache = async_lazy_singleton(_build_semantic_query_cache)
