# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
LLM Response Cache - Dual-tier L1/L2 caching for LLM responses.

Restored from archived async_llm_interface.py as part of Issue #551.
Provides significant performance improvements:
- L1: In-memory LRU cache (fastest, 100 items default)
- L2: Redis cache with TTL (persistence across restarts)
- 3-5x faster cache lookups for repeated queries
"""

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List

import xxhash

from autobot_shared.audit_chain import canonical_bytes
from autobot_shared.content_digest import content_digest
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import ModelConfig

logger = get_logger(__name__)


def _json_schema_digest(schema: Dict[str, Any] | None) -> str | None:
    """Digest of *schema* as canonical JSON, so key order does not matter; None when unset (#23584).

    A schema with no JSON form gets a fresh value each call: the request never shares a reply, and never fails.
    """
    if schema is None:
        return None
    try:
        return content_digest(canonical_bytes(schema))
    except (TypeError, ValueError, RecursionError) as e:
        logger.warning("json_schema has no canonical JSON form, reply will not be reused: %s", type(e).__name__)
        return uuid.uuid4().hex


@dataclass
class CachedResponse:
    """Cached LLM response data structure."""

    content: str
    model: str
    tokens_used: int | None = None
    processing_time: float = 0.0
    metadata: Dict[str, Any] = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


class LLMResponseCache:
    """
    Dual-tier L1/L2 caching system for LLM responses.

    L1 Cache: In-memory LRU cache for fastest access (sub-millisecond)
    L2 Cache: Redis cache with TTL for persistence and cross-process sharing

    Performance Impact:
    - L1 hit: ~0.001ms (memory access)
    - L2 hit: ~1-5ms (Redis network call)
    - Cache miss: 100-10000ms (LLM API call)

    This provides 3-5x faster cache lookups compared to single-tier caching.

    Issue: #743 - Memory Optimization (Phase 3.3)
    Reads default L1 size from config.cache.l1.llm_response
    Reads default L2 TTL from config.cache.l2.llm_response
    """

    def __init__(
        self,
        memory_cache_max_size: int = None,
        redis_ttl: int = None,
        redis_database: str = "main",
    ):
        """
        Initialize the dual-tier cache.

        Args:
            memory_cache_max_size: Max L1 items (default from SSOT config.cache.l1.llm_response)
            redis_ttl: L2 TTL seconds (default from SSOT config.cache.l2.llm_response)
            redis_database: Redis database name for L2 cache
        """
        # L1 In-memory cache
        self._memory_cache: Dict[str, CachedResponse] = {}
        self._memory_cache_access: List[str] = []  # LRU tracking
        # Issue #743: Read from SSOT config, allow explicit override
        self._memory_cache_max_size = (
            memory_cache_max_size if memory_cache_max_size is not None else config.cache.l1.llm_response
        )

        # L2 Redis cache configuration
        # Issue #743: Read from SSOT config, allow explicit override
        self._redis_ttl = redis_ttl if redis_ttl is not None else config.cache.l2.llm_response
        self._redis_database = redis_database

        # Cache metrics
        self._metrics = {
            "l1_hits": 0,
            "l2_hits": 0,
            "misses": 0,
            "total_requests": 0,
            "l1_evictions": 0,
        }

        # Lock for thread safety
        self._lock = asyncio.Lock()

        logger.info(
            f"LLM Response Cache initialized: L1={memory_cache_max_size} items, "
            f"L2 TTL={redis_ttl}s, Redis DB={redis_database}"
        )

    @property
    def name(self) -> str:
        """Unique cache identifier."""
        return "llm_l1"

    @property
    def size(self) -> int:
        """Current number of items in L1 cache."""
        return len(self._memory_cache)

    @property
    def max_size(self) -> int:
        """Maximum capacity of L1 cache."""
        return self._memory_cache_max_size

    def generate_cache_key(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float,
        top_k: int = ModelConfig.DEFAULT_TOP_K,
        top_p: float | None = None,
        max_tokens: int | None = None,
        structured_output: bool = False,
        provider: str | None = None,
        json_schema: Dict[str, Any] | None = None,
    ) -> str:
        """
        Generate cache key with high-performance xxhash (3-5x faster than MD5).

        Uses tuple-based key construction for better performance than JSON
        serialization.

        Args:
            messages: List of message dicts with role and content
            model: Model name
            temperature: LLM temperature setting
            top_k: Top-k sampling parameter
            top_p: Top-p (nucleus) sampling parameter; None when the caller left it
                unset, so it never collides with an explicit value (#23428).
            max_tokens: Output token ceiling — part of the key so calls that
                differ only by max_tokens (e.g. a 1024-token extraction vs a
                full-length chat) don't collide (#10597).
            structured_output: Whether JSON output is forced — part of the key so
                a structured request never reuses a free-text cached response,
                and vice versa (#10665).
            provider: The provider the caller asked for; different providers answer differently (#23584).
            json_schema: The schema a structured reply must match, keyed by its canonical digest (#23584).

        Returns:
            Cache key string in format "llm_cache:{hash}"
        """
        # Use tuple instead of JSON for better performance
        key_data = (
            tuple((m.get("role", ""), m.get("content", "")) for m in messages),
            model,
            temperature,
            top_k,
            top_p,
            max_tokens,
            structured_output,
            provider,
            _json_schema_digest(json_schema),
        )

        # xxhash is 3-5x faster than MD5 for cache key generation.
        # #14731: encode explicitly — xxhash 4 removed str input and raises
        # "Strings must be encoded before hashing". The digest is unchanged
        # from what xxhash 3 produced for the same text, since 3 encoded as
        # UTF-8 internally, so existing cache entries stay addressable.
        content_hash = xxhash.xxh64(str(key_data).encode("utf-8")).hexdigest()
        return f"llm_cache:{content_hash}"

    def _parse_cached_data(self, cached_data: bytes) -> CachedResponse:
        """
        Parse cached data bytes into CachedResponse. Issue #620.

        Args:
            cached_data: Raw bytes from Redis cache

        Returns:
            CachedResponse object
        """
        data = json.loads(cached_data.decode("utf-8"))
        return CachedResponse(
            content=data.get("content", ""),
            model=data.get("model", ""),
            tokens_used=data.get("tokens_used"),
            processing_time=data.get("processing_time", 0.0),
            metadata=data.get("metadata", {}),
        )

    async def _check_l2_cache(self, cache_key: str) -> CachedResponse | None:
        """
        Check L2 Redis cache and promote to L1 on hit. Issue #620.

        Args:
            cache_key: Cache key to lookup

        Returns:
            CachedResponse if found, None otherwise
        """
        redis_client = await get_async_redis_client(database=self._redis_database)
        if not redis_client:
            return None

        cached_data = await redis_client.get(cache_key)
        if not cached_data:
            return None

        response = self._parse_cached_data(cached_data)
        await self._store_memory_cache(cache_key, response)
        self._metrics["l2_hits"] += 1
        logger.debug(f"L2 Redis cache hit: {cache_key[:24]}...")
        return response

    async def get(self, cache_key: str) -> CachedResponse | None:
        """
        Get cached response with L1/L2 lookup. Issue #620.

        Args:
            cache_key: Cache key from generate_cache_key()

        Returns:
            CachedResponse if found, None if cache miss
        """
        async with self._lock:
            self._metrics["total_requests"] += 1
            if cache_key in self._memory_cache:
                self._memory_cache_access.remove(cache_key)
                self._memory_cache_access.append(cache_key)
                self._metrics["l1_hits"] += 1
                logger.debug(f"L1 memory cache hit: {cache_key[:24]}...")
                return self._memory_cache[cache_key]

        try:
            result = await self._check_l2_cache(cache_key)
            if result:
                return result
        except Exception as e:
            logger.debug(f"L2 cache retrieval failed (non-critical): {e}")

        self._metrics["misses"] += 1
        return None

    def evict(self, count: int) -> int:
        """
        Evict oldest items from L1 memory cache.

        Args:
            count: Number of items to evict

        Returns:
            Actual number of items evicted
        """
        evicted = 0
        for _ in range(min(count, len(self._memory_cache))):
            if self._memory_cache_access:
                oldest_key = self._memory_cache_access.pop(0)
                if oldest_key in self._memory_cache:
                    del self._memory_cache[oldest_key]
                    evicted += 1
                    self._metrics["l1_evictions"] += 1
        return evicted

    async def _store_memory_cache(self, cache_key: str, response: CachedResponse) -> None:
        """
        Store response in L1 memory cache with LRU eviction.

        Args:
            cache_key: Cache key
            response: Response to cache
        """
        async with self._lock:
            # LRU eviction if cache is full
            if len(self._memory_cache) >= self._memory_cache_max_size:
                oldest_key = self._memory_cache_access.pop(0)
                del self._memory_cache[oldest_key]
                self._metrics["l1_evictions"] += 1
                logger.debug(f"L1 cache eviction: {oldest_key[:24]}...")

            self._memory_cache[cache_key] = response
            if cache_key not in self._memory_cache_access:
                self._memory_cache_access.append(cache_key)

    async def set(self, cache_key: str, response: CachedResponse, skip_redis: bool = False) -> None:
        """
        Cache response in both L1 memory and L2 Redis.

        Args:
            cache_key: Cache key
            response: Response to cache
            skip_redis: If True, only cache in L1 (useful for large responses)
        """
        # Store in L1 memory cache
        await self._store_memory_cache(cache_key, response)

        if skip_redis:
            return

        # Store in L2 Redis cache
        try:
            redis_client = await get_async_redis_client(database=self._redis_database)
            if redis_client:
                # Optimize metadata storage - only keep essential data
                essential_metadata = {
                    "request_id": (response.metadata.get("request_id") if response.metadata else None),
                    "chunks_received": (response.metadata.get("chunks_received") if response.metadata else None),
                    "streaming": (response.metadata.get("streaming", False) if response.metadata else False),
                }

                data = {
                    "content": response.content,
                    "model": response.model,
                    "tokens_used": response.tokens_used,
                    "processing_time": response.processing_time,
                    "metadata": essential_metadata,
                }

                await redis_client.set(cache_key, json.dumps(data), ex=self._redis_ttl)
                logger.debug(f"Cached in L1+L2: {cache_key[:24]}... (TTL={self._redis_ttl}s)")
        except Exception as e:
            logger.debug(f"L2 Redis cache storage failed (non-critical): {e}")

    def get_stats(self) -> Dict[str, Any]:
        """Return cache statistics for CacheProtocol compliance."""
        total = self._metrics["total_requests"]
        total_hits = self._metrics["l1_hits"] + self._metrics["l2_hits"]
        hit_rate = (total_hits / total) if total > 0 else 0.0

        return {
            "name": self.name,
            "size": len(self._memory_cache),
            "max_size": self._memory_cache_max_size,
            "hits": total_hits,
            "misses": self._metrics["misses"],
            "hit_rate": hit_rate,
        }

    def get_metrics(self) -> Dict[str, Any]:
        """
        Get cache performance metrics (detailed version for monitoring).

        Returns:
            Dictionary with cache statistics including hit rates
        """
        total = self._metrics["total_requests"]
        l1_hits = self._metrics["l1_hits"]
        l2_hits = self._metrics["l2_hits"]
        self._metrics["misses"]

        l1_hit_rate = (l1_hits / total * 100) if total > 0 else 0.0
        l2_hit_rate = (l2_hits / total * 100) if total > 0 else 0.0
        total_hit_rate = ((l1_hits + l2_hits) / total * 100) if total > 0 else 0.0

        return {
            **self._metrics,
            "l1_hit_rate": round(l1_hit_rate, 2),
            "l2_hit_rate": round(l2_hit_rate, 2),
            "total_hit_rate": round(total_hit_rate, 2),
            "l1_cache_size": len(self._memory_cache),
            "l1_max_size": self._memory_cache_max_size,
        }

    async def clear(self) -> None:
        """Clear L1 memory cache (CacheProtocol compliance)."""
        self._memory_cache.clear()
        self._memory_cache_access.clear()
        logger.info("L1 cache cleared")

    def clear_l1(self) -> int:
        """
        Clear L1 memory cache.

        Returns:
            Number of entries cleared
        """
        count = len(self._memory_cache)
        self._memory_cache.clear()
        self._memory_cache_access.clear()
        logger.info(f"L1 cache cleared: {count} entries removed")
        return count

    async def clear_l2(self, pattern: str = "llm_cache:*") -> int:
        """
        Clear L2 Redis cache entries matching pattern.

        Args:
            pattern: Redis key pattern to match (default: all LLM cache keys)

        Returns:
            Number of entries deleted (0 only when no key matched)

        Raises:
            RuntimeError: Redis is unavailable, so nothing was cleared.
            Exception: any Redis failure is logged at error level and re-raised, so a
                failed clear is never mistaken for an empty cache (#19801).
        """
        try:
            redis_client = await get_async_redis_client(database=self._redis_database)
            if not redis_client:
                raise RuntimeError("L2 cache clear failed: Redis client unavailable")
            keys = [key async for key in redis_client.scan_iter(match=pattern)]
            if not keys:
                return 0
            deleted = await redis_client.delete(*keys)
            logger.info(f"L2 cache cleared: {deleted} entries removed")
            return deleted
        except Exception as e:
            logger.error(f"L2 cache clear failed: {e}")
            raise

    async def clear_all(self) -> Dict[str, int]:
        """
        Clear both L1 and L2 caches.

        Returns:
            Dictionary with counts of cleared entries

        Raises:
            Exception: the L2 failure from ``clear_l2``; L1 is already cleared by then.
        """
        l1_count = self.clear_l1()
        l2_count = await self.clear_l2()
        return {"l1_cleared": l1_count, "l2_cleared": l2_count}


# Global cache instance — both sync and async callers share the same singleton (#5657)
get_llm_cache = lazy_singleton(LLMResponseCache)


__all__ = [
    "LLMResponseCache",
    "CachedResponse",
    "get_llm_cache",
]
