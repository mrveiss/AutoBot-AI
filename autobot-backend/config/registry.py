#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Config Registry - Centralized Configuration Access
===================================================

Redis-backed configuration registry with lazy loading and graceful fallbacks.
Eliminates duplicate _get_ssot_config() functions across the codebase.

ARCHITECTURE:
- Lazy Redis connection (only when first accessed)
- Local cache with TTL (default 60s, AUTOBOT_CONFIG_REGISTRY_CACHE_TTL_SECONDS),
  including a negative cache for keys Redis holds nothing for (#18998)
- Never waits for Redis on an event loop: ``get`` answers from memory there and a background
  thread refreshes the key (#18998)
- A clear reaches every process: ``invalidate_all_processes`` replaces a shared epoch that each
  process compares every AUTOBOT_CONFIG_REGISTRY_EPOCH_CHECK_SECONDS (#22488)
- Five-tier fallback: Cache -> Redis -> Environment -> Registry Defaults -> Caller Default

USAGE:
    from config.registry import ConfigRegistry

    # Get single value with fallback
    redis_host = ConfigRegistry.get("redis.host")  # SSOT default via registry_defaults

    # Get section as dict
    redis_config = ConfigRegistry.get_section("redis")

Issue: #751 - Consolidate Common Utilities
"""

import asyncio
import json
import logging
import os
import sys
import threading
import time
import uuid
from typing import Any, Dict

from autobot_shared.env_utils import env_float, env_float_clamped
from autobot_shared.redis_utils import decode_redis_value
from config.background_refresher import BackgroundRefresher

# stdlib logging avoids circular import: network_constants → config.registry → get_logger
# → logging_manager → from config import config_manager (partially initialized) GH#7765
logger = logging.getLogger(__name__)

# Redis key prefix for all config values
REDIS_CONFIG_PREFIX = "autobot:config:"

# Issue #12674: how long to stop re-dialling Redis after a failed connect.
# Without this the registry re-attempted a blocking sync connect on EVERY
# lookup, so a single import that resolves ~29 config keys with Redis
# unreachable opened 29 connections and tripped the 'main' circuit breaker.
# Bounded so a Redis that comes up after the config layer is still picked up.
REDIS_RETRY_INTERVAL_SECONDS = env_float("AUTOBOT_CONFIG_REGISTRY_REDIS_RETRY_SECONDS", 30)
# Deadline for acquiring the async client: pool creation retries with backoff (30s+) when Redis refuses connections.
REDIS_ACQUIRE_TIMEOUT_SECONDS = env_float_clamped(
    "AUTOBOT_CONFIG_REGISTRY_REDIS_ACQUIRE_TIMEOUT_SECONDS", 2.0, positive_finite=True
)

# Issue #18998: how long a resolved value, and the fact that Redis holds nothing
# for a key, are served from process memory before Redis is asked again. A write
# through another process becomes visible here within this many seconds.
CACHE_TTL_SECONDS = env_float_clamped("AUTOBOT_CONFIG_REGISTRY_CACHE_TTL_SECONDS", 60.0, 0.0, 3600.0)

# Issue #22488: how often a process that is serving cached values compares the shared epoch, so how
# long another process may keep serving what a config cache clear dropped.
EPOCH_CHECK_SECONDS = env_float_clamped("AUTOBOT_CONFIG_REGISTRY_EPOCH_CHECK_SECONDS", 5.0, 0.0, 3600.0)

# Registry key of the epoch. An opaque random token, never a counter, for the reason given in
# autobot_shared.membership_epoch.new_epoch_token. Missing until the first clear.
EPOCH_KEY = "_registry.epoch"

_CLIENT_MODULE = "autobot_shared.redis_client"


# Returned by _fetch_from_redis when Redis could not answer (the GET raised), as opposed to
# None, which means Redis answered and holds nothing. Only the latter may be remembered.
_FETCH_FAILED = object()


def _now() -> float:
    """Wall clock for cache ageing; a seam so tests can advance time."""
    return time.time()


def _on_event_loop() -> bool:
    """True when the calling thread is running an event loop, which a sync Redis call would block."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class ConfigRegistry:
    """
    Centralized configuration registry with Redis backing.

    Thread-safe singleton that provides:
    - Lazy Redis connection (deferred until first access)
    - Local caching with configurable TTL
    - Graceful fallback chain: Cache -> Redis -> Env -> Registry Defaults -> Caller Default
    """

    _redis_client = None
    _cache: Dict[str, Any] = {}
    _cache_timestamps: Dict[str, float] = {}
    _lock = threading.RLock()
    # Held while dialling Redis. Not ``_lock``: a background dial must not make a cache read on the
    # event loop wait. Re-entrant, because a dial can read config through this registry (#12647).
    _connect_lock = threading.RLock()
    _ttl_seconds = CACHE_TTL_SECONDS
    # Issue #18998: negative cache. key -> time Redis was last found to hold
    # nothing for it. Only the Redis miss is remembered; env and registry
    # defaults are re-resolved on every read (an env lookup and a dict lookup),
    # so different caller defaults for one key stay correct.
    _miss_timestamps: Dict[str, float] = {}
    _initialized = False
    # Issue #12674: monotonic deadline before which _get_redis() skips dialling
    # Redis because the previous connect attempt failed.
    _redis_retry_after: float = 0.0
    # Issue #22488: the epoch the cached values belong to, and when it was last compared.
    _seen_epoch: "str | None" = None
    _epoch_checked_at: "float | None" = None
    # Bumped whenever the cached values are dropped, so a read that began before is not cached after.
    _generation: int = 0
    # Issue #18998: reads keys off the event loop for ``get`` calls made on it.
    _refresher = BackgroundRefresher(lambda key: ConfigRegistry._read_in_background(key), "config-registry-refresh")

    @classmethod
    def get(cls, key: str, default: Any = None) -> Any:
        """
        Get configuration value with fallback chain.

        Off the event loop a refresh does a sync Redis GET. On the event loop it never waits
        for Redis (#18998): it answers from memory, env or the defaults, and a background thread
        reads the key, so a value only Redis holds is seen from the next read on. Code that needs
        the Redis value on its first read there uses :meth:`aget`.

        Args:
            key: Config key in dot notation (e.g., "redis.host")
            default: Default value if not found anywhere

        Returns:
            Configuration value from Redis, env, or default
        """
        try:
            on_loop = _on_event_loop()
            hit, cached, redis_missed = cls._lookup_cache(key)
            if (hit or redis_missed) and cls._epoch_check_due():
                if on_loop:
                    cls._refresher.request(EPOCH_KEY)
                elif cls._compare_epoch(cls._fetch_epoch()):
                    hit, cached, redis_missed = cls._lookup_cache(key)
            if hit:
                return cached
            # Try Redis, unless it was recently found to hold nothing for key
            if not redis_missed:
                value = cls._expired_while_refreshing(key) if on_loop else cls._fetch_and_absorb(key)
                if value is not None:
                    return value
            return cls._resolve_without_redis(key, default)
        except Exception as e:
            logger.warning("Config lookup failed for %s: %s", key, e)
            return default

    @classmethod
    async def aget(cls, key: str, default: Any = None) -> Any:
        """Non-blocking :meth:`get` for code on the event loop (#18998).

        Same cache, negative cache, TTL and fallback chain as ``get``; only the
        Redis read differs (async client), so a refresh never blocks the loop and
        the sync client is never touched.
        """
        try:
            hit, cached, redis_missed = cls._lookup_cache(key)
            if (hit or redis_missed) and cls._epoch_check_due():
                if cls._compare_epoch(await cls._afetch_from_redis(EPOCH_KEY)):
                    hit, cached, redis_missed = cls._lookup_cache(key)
            if hit:
                return cached
            if not redis_missed:
                generation = cls._generation
                fetched = await cls._afetch_from_redis(key)
                value = cls._absorb_fetch(key, fetched, cls._store_miss, generation)
                if value is not None:
                    return value
            return cls._resolve_without_redis(key, default)
        except Exception as e:
            logger.warning("Config lookup failed for %s: %s", key, e)
            return default

    @classmethod
    def _lookup_cache(cls, key: str) -> "tuple[bool, Any, bool]":
        """``(hit, cached value, redis recently missed)`` for *key*, from process memory only."""
        with cls._lock:
            if cls._is_cache_valid(key):
                return True, cls._cache[key], False
            return False, None, cls._is_miss_valid(key)

    @classmethod
    def _epoch_check_due(cls) -> bool:
        """True once per ``EPOCH_CHECK_SECONDS`` while cached values are served (#22488)."""
        with cls._lock:
            now = _now()
            if cls._epoch_checked_at is None:
                cls._epoch_checked_at = now
                return False
            if now - cls._epoch_checked_at < EPOCH_CHECK_SECONDS:
                return False
            cls._epoch_checked_at = now
            return True

    @classmethod
    def _fetch_epoch(cls) -> "str | None | object":
        """The shared epoch through the sync client; no client is a failure, not a missing epoch."""
        fetched = cls._fetch_from_redis(EPOCH_KEY)
        return _FETCH_FAILED if fetched is None and cls._redis_client is None else fetched

    @classmethod
    def _compare_epoch(cls, epoch: Any) -> bool:
        """Drop the cached values and return True when *epoch* is not the one they belong to.

        An epoch that could not be read changes nothing: the values stay until their TTL.
        """
        with cls._lock:
            if epoch is _FETCH_FAILED or epoch == cls._seen_epoch:
                return False
            cls._drop_values()
            cls._seen_epoch = epoch
            return True

    @classmethod
    def _expired_while_refreshing(cls, key: str) -> Any:
        """Queue a background read of *key*; its expired value meanwhile, None when there is none.

        With no client yet and none to be had (the failed-connect backoff, or the client module still
        importing, which another thread must not wait on), nothing is queued and nothing expired is
        served: the answer is the same env or default that ``get`` gives off the event loop.
        """
        if time.monotonic() < cls._redis_retry_after:
            return None
        if cls._redis_client is None and not hasattr(sys.modules.get(_CLIENT_MODULE), "get_redis_client"):
            return None
        with cls._lock:
            expired = cls._cache.get(key)
        cls._refresher.request(key)
        return expired

    @classmethod
    def _read_in_background(cls, key: str) -> None:
        """What the background thread does with one requested key."""
        if key == EPOCH_KEY:
            cls._compare_epoch(cls._fetch_epoch())
        elif cls._fetch_and_absorb(key) is None:
            cls._drop_expired(key)

    @classmethod
    def _drop_expired(cls, key: str) -> None:
        """Forget an expired value Redis did not confirm, so it is not served again."""
        with cls._lock:
            if not cls._is_cache_valid(key):
                cls._cache.pop(key, None)
                cls._cache_timestamps.pop(key, None)

    @classmethod
    def _fetch_and_absorb(cls, key: str) -> Any:
        """Read *key* through the sync client and cache the answer; None when there is none to use."""
        generation = cls._generation
        return cls._absorb_fetch(key, cls._fetch_from_redis(key), cls._remember_miss, generation)

    @classmethod
    def _absorb_fetch(cls, key: str, fetched: Any, remember_miss, generation: int) -> Any:
        """Cache a Redis answer; return the value, or None when there is none to use.

        ``_FETCH_FAILED`` (Redis could not answer) is never remembered; ``None``
        (Redis answered, holds nothing) is, through *remember_miss*. An answer to a read
        that began before the cache was last dropped (*generation*) is used, not cached.
        """
        if fetched is _FETCH_FAILED:
            return None
        if generation != cls._generation:
            return fetched
        if fetched is None:
            remember_miss(key)
            return None
        cls._update_cache(key, fetched)
        return fetched

    @classmethod
    def _resolve_without_redis(cls, key: str, default: Any) -> Any:
        """Env var, then registry default, then the caller's default."""
        # AUTOBOT_REDIS_HOST format
        env_key = f"AUTOBOT_{key.upper().replace('.', '_')}"
        env_value = os.getenv(env_key)  # ssot-config-exempt: dynamic config key lookup
        if env_value is not None:
            cls._update_cache(key, env_value)
            return env_value

        from config.registry_defaults import get_default

        registry_default = get_default(key)
        if registry_default is not None:
            return registry_default

        # Caller's default is never cached
        return default

    @classmethod
    def _is_miss_valid(cls, key: str) -> bool:
        """True while a recorded Redis miss for *key* has not expired. Hold ``_lock``."""
        stamp = cls._miss_timestamps.get(key)
        return stamp is not None and (_now() - stamp) < cls._ttl_seconds

    @classmethod
    def _remember_miss(cls, key: str) -> None:
        """Record that Redis holds nothing for *key*.

        Only when a client answered: with no client (outage, or the transient
        circular-import window) the miss says nothing about Redis, and
        remembering it would hide a value for a full TTL after Redis returns.
        """
        if cls._redis_client is None:
            return
        cls._store_miss(key)

    @classmethod
    def _store_miss(cls, key: str) -> None:
        """Record that a Redis client answered and holds nothing for *key*."""
        with cls._lock:
            cls._miss_timestamps[key] = _now()

    @classmethod
    def _is_cache_valid(cls, key: str) -> bool:
        """Check if cached value exists and is not expired."""
        if key not in cls._cache:
            return False
        if key not in cls._cache_timestamps:
            return False
        age = _now() - cls._cache_timestamps[key]
        return age < cls._ttl_seconds

    @classmethod
    def _update_cache(cls, key: str, value: Any) -> None:
        """Update cache with new value and timestamp."""
        with cls._lock:
            cls._cache[key] = value
            cls._cache_timestamps[key] = _now()
            cls._miss_timestamps.pop(key, None)

    @classmethod
    def _fetch_from_redis(cls, key: str) -> "str | None | object":
        """Fetch value from Redis.

        Returns the value, ``None`` when Redis answered and holds nothing, or
        ``_FETCH_FAILED`` when the GET raised (never remembered as a miss).
        """
        try:
            redis_client = cls._get_redis()
            if redis_client is None:
                return None
            return cls._decoded(redis_client.get(f"{REDIS_CONFIG_PREFIX}{key}"))
        except Exception as e:
            logger.debug("Redis fetch failed for %s: %s", key, e)
            return _FETCH_FAILED

    @classmethod
    async def _afetch_from_redis(cls, key: str) -> "str | None | object":
        """Async twin of ``_fetch_from_redis`` (#18998): same result contract.

        No client (outage, backoff window) is ``_FETCH_FAILED`` here: it must not be
        remembered as a miss, exactly as the sync path's no-client guard.
        """
        try:
            redis_client = await cls._aget_redis()
            if redis_client is None:
                return _FETCH_FAILED
            return cls._decoded(await redis_client.get(f"{REDIS_CONFIG_PREFIX}{key}"))
        except Exception as e:
            logger.debug("Async Redis fetch failed for %s: %s", key, e)
            return _FETCH_FAILED

    @staticmethod
    def _decoded(value: Any) -> "str | None":
        """A Redis reply as text; None stays None."""
        if value is None:
            return None
        return decode_redis_value(value)

    @classmethod
    async def _aget_redis(cls):
        """Async client for the registry's database, honouring the failed-connect backoff (#12674).

        Not cached on the class: async pools are bound to an event loop.
        """
        if time.monotonic() < cls._redis_retry_after:
            return None
        try:
            from autobot_shared.redis_client import get_async_redis_client

            client = await asyncio.wait_for(
                get_async_redis_client(database="main"), timeout=REDIS_ACQUIRE_TIMEOUT_SECONDS
            )
        except Exception as e:
            logger.debug("Async Redis connection failed: %s", e)
            client = None
        if client is None:
            cls._redis_retry_after = time.monotonic() + REDIS_RETRY_INTERVAL_SECONDS
        return client

    @classmethod
    def _get_redis(cls):
        """Lazy Redis connection - only when first needed.

        Issue #12674: a failed connect is remembered for
        ``REDIS_RETRY_INTERVAL_SECONDS`` instead of being retried on every
        lookup. Redis is an optional tier in the fallback chain, so when it is
        unreachable the registry must degrade to env/registry_defaults without
        spending a blocking connect (and a circuit-breaker failure) per key.
        """
        if cls._redis_client is not None:
            return cls._redis_client

        with cls._connect_lock:
            if cls._redis_client is not None:
                return cls._redis_client
            if time.monotonic() < cls._redis_retry_after:
                return None

            # #20008: reached while redis_client is itself importing (its loggers load this package), so
            # importing it here would fail partway. Same outcome as below, without the loop.
            loading = sys.modules.get(_CLIENT_MODULE)
            if loading is not None and not hasattr(loading, "get_redis_client"):
                return None

            try:
                from autobot_shared.redis_client import get_redis_client
            except ImportError as e:
                # Transient, NOT a Redis outage: autobot_shared.redis_client
                # imports network_constants, whose module-level constants resolve
                # through this registry while network_constants is still
                # mid-import. Returning None lets the caller fall back to
                # env/registry_defaults; arming the retry guard here would
                # wrongly suppress Redis-backed config on a healthy system.
                logger.debug("Redis client not importable yet (circular import): %s", e)
                return None

            try:
                client = get_redis_client(database="main")
            except Exception as e:
                logger.debug("Redis connection failed: %s", e)
                client = None

            if client is None:
                cls._redis_retry_after = time.monotonic() + REDIS_RETRY_INTERVAL_SECONDS
                return None

            cls._redis_client = client
            return client

    @classmethod
    def clear_cache(cls) -> None:
        """Clear this process's cached values; :meth:`invalidate_all_processes` reaches the others."""
        with cls._lock:
            cls._drop_values()
            cls._seen_epoch = None
            cls._epoch_checked_at = None
            cls._redis_client = None
            # Issue #12674: also drop the failed-connect backoff so a cleared
            # registry re-probes Redis immediately instead of staying degraded.
            cls._redis_retry_after = 0.0

    @classmethod
    def _drop_values(cls) -> None:
        """Forget every cached value and miss. Hold ``_lock``."""
        cls._generation += 1
        cls._cache.clear()
        cls._cache_timestamps.clear()
        cls._miss_timestamps.clear()

    @classmethod
    async def invalidate_all_processes(cls) -> bool:
        """Clear this process's cache and make every other process drop its own (#22488).

        Replaces the shared epoch; a process serving cached values compares it at most
        ``EPOCH_CHECK_SECONDS`` later. False when Redis did not take the new epoch: then only this
        process was cleared, and the others keep their values until the TTL.
        """
        cls.clear_cache()
        epoch = uuid.uuid4().hex
        try:
            client = await cls._aget_redis()
            if client is None:
                return False
            await client.set(f"{REDIS_CONFIG_PREFIX}{EPOCH_KEY}", epoch)
        except Exception as e:
            logger.warning("Config cache clear did not reach the other processes: %s", e)
            return False
        cls._compare_epoch(epoch)
        return True

    @classmethod
    def cache_size(cls) -> int:
        """How many resolved values this process has cached."""
        with cls._lock:
            return len(cls._cache)

    @classmethod
    def get_section(cls, prefix: str) -> Dict[str, Any]:
        """
        Get all config values matching a prefix as a dictionary.

        Args:
            prefix: Key prefix (e.g., "redis" returns all "redis.*" keys)

        Returns:
            Dictionary with keys stripped of prefix
        """
        result = {}
        prefix_dot = f"{prefix}."

        with cls._lock:
            for key, value in cls._cache.items():
                if key.startswith(prefix_dot):
                    short_key = key[len(prefix_dot) :]
                    result[short_key] = value

        return result

    @classmethod
    def set(cls, key: str, value: Any) -> bool:
        """
        Set configuration value in Redis and local cache.

        Args:
            key: Config key in dot notation
            value: Value to store

        Returns:
            True if successfully stored in Redis, False otherwise
        """
        try:
            redis_client = cls._get_redis()
            if redis_client is not None:
                redis_key = f"{REDIS_CONFIG_PREFIX}{key}"
                # str() of a dict is a Python repr no reader can parse back.
                stored = json.dumps(value) if isinstance(value, (dict, list)) else str(value)
                redis_client.set(redis_key, stored)

            cls._update_cache(key, value)
            return True
        except Exception as e:
            logger.warning("Config set failed for %s: %s", key, e)
            cls._update_cache(key, value)  # Still cache locally
            return False

    @classmethod
    def refresh(cls, key: str) -> Any:
        """
        Force refresh a key from Redis, bypassing cache. Call it off the event loop: there
        :meth:`get` does not wait for Redis.

        Args:
            key: Config key to refresh

        Returns:
            Fresh value from Redis or None
        """
        with cls._lock:
            if key in cls._cache:
                del cls._cache[key]
            if key in cls._cache_timestamps:
                del cls._cache_timestamps[key]
            cls._miss_timestamps.pop(key, None)

        return cls.get(key)
