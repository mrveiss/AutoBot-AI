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
- Once the server is started (``start_serving``), ``get`` never waits for Redis on an event loop:
  it answers from memory and a background thread refreshes the key (#18998)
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
import threading
import time
import uuid
from typing import Any, Dict, Iterable

from autobot_shared.env_utils import env_float_clamped
from config.background_refresher import BackgroundRefresher
from config.registry_redis import FETCH_FAILED, REDIS_ACQUIRE_TIMEOUT_SECONDS, REDIS_CONFIG_PREFIX, RegistryRedis

# stdlib logging avoids circular import: network_constants → config.registry → get_logger
# → logging_manager → from config import config_manager (partially initialized) GH#7765
logger = logging.getLogger(__name__)

# Issue #18998: how long a resolved value, and the fact that Redis holds nothing
# for a key, are served from process memory before Redis is asked again. A write
# through another process becomes visible here within this many seconds.
CACHE_TTL_SECONDS = env_float_clamped("AUTOBOT_CONFIG_REGISTRY_CACHE_TTL_SECONDS", 60.0, 0.0, 3600.0)

# Issue #22488: how often a process that is serving cached values compares the shared epoch, so how
# long another process may keep serving what a config cache clear dropped.
EPOCH_CHECK_SECONDS = env_float_clamped("AUTOBOT_CONFIG_REGISTRY_EPOCH_CHECK_SECONDS", 5.0, 1.0, 3600.0)

# Registry key of the epoch. An opaque random token, never a counter, for the reason given in
# autobot_shared.membership_epoch.new_epoch_token. Missing until the first clear.
EPOCH_KEY = "_registry.epoch"

# The server start waits for these: a router built from them is kept for the life of the process
# (llm_shared/tiered_routing/registry.py, services/llm_service.py).
_ROUTING_KEYS = ("llm.tiered_routing", "backend.llm.routing_strategy")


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


class ConfigRegistry(RegistryRedis):
    """
    Centralized configuration registry with Redis backing.

    Thread-safe singleton that provides:
    - Lazy Redis connection (deferred until first access)
    - Local caching with configurable TTL
    - Graceful fallback chain: Cache -> Redis -> Env -> Registry Defaults -> Caller Default
    """

    _cache: Dict[str, Any] = {}
    _cache_timestamps: Dict[str, float] = {}
    _lock = threading.RLock()
    _ttl_seconds = CACHE_TTL_SECONDS
    # Issue #18998: negative cache. key -> time Redis was last found to hold
    # nothing for it. Only the Redis miss is remembered; env and registry
    # defaults are re-resolved on every read (an env lookup and a dict lookup),
    # so different caller defaults for one key stay correct.
    _miss_timestamps: Dict[str, float] = {}
    _initialized = False
    # Issue #22488: the epoch the cached values belong to, and when it was last compared.
    _seen_epoch: "str | None" = None
    _epoch_checked_at: "float | None" = None
    # Bumped whenever the cached values are dropped, so a read that began before is not cached after.
    _generation: int = 0
    # Issue #18998: set by ``start_serving``; from then on ``get`` calls made on an event loop answer
    # from memory and leave the reading to ``_refresher``.
    _serving = False
    _refresher = BackgroundRefresher(lambda key: ConfigRegistry._read_in_background(key), "config-registry-refresh")

    @classmethod
    def get(cls, key: str, default: Any = None) -> Any:
        """
        Get configuration value with fallback chain.

        A refresh does a sync Redis GET, except on the event loop of a server that has started
        (#18998): there it answers with the last known value, env or the defaults, and a background
        thread reads the key. Code on the loop that needs Redis' answer now uses :meth:`aget`.

        Args:
            key: Config key in dot notation (e.g., "redis.host")
            default: Default value if not found anywhere

        Returns:
            Configuration value from Redis, env, or default
        """
        try:
            on_loop = cls._serving and _on_event_loop()
            hit, cached, redis_missed = cls._lookup_cache(key)
            if (hit or redis_missed) and cls._epoch_check_due():
                if on_loop:
                    cls._request_read(EPOCH_KEY)
                elif cls._compare_epoch(cls._fetch_answer(EPOCH_KEY)):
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
    def peek(cls, key: str, default: Any = None) -> Any:
        """What :meth:`get` last had for *key*, else env or the registry default (#18357).

        Reads no Redis, requests no background read and stores nothing, so it changes no later answer.
        """
        with cls._lock:
            held = cls._cache.get(key)
        return held if held is not None else cls._resolve_without_redis(key, default, remember=False)

    @classmethod
    def _lookup_cache(cls, key: str) -> "tuple[bool, Any, bool]":
        """``(hit, cached value, redis recently missed)`` for *key*, from process memory only."""
        with cls._lock:
            if cls._is_cache_valid(key):
                return True, cls._cache[key], False
            return False, None, cls._is_miss_valid(key)

    @classmethod
    def _epoch_check_due(cls) -> bool:
        """True once per ``EPOCH_CHECK_SECONDS`` while cached values are served (#22488).

        The clock runs from the first answer cached, so that one is not served longer unchecked either.
        """
        with cls._lock:
            now = _now()
            if cls._epoch_checked_at is None:
                cls._epoch_checked_at = now
            if now - cls._epoch_checked_at < EPOCH_CHECK_SECONDS:
                return False
            cls._epoch_checked_at = now
            return True

    @classmethod
    def _fetch_answer(cls, key: str) -> "str | None | object":
        """``_fetch_from_redis`` where no client is a failure too, not an answer that nothing is held."""
        fetched = cls._fetch_from_redis(key)
        return FETCH_FAILED if fetched is None and cls._redis_client is None else fetched

    @classmethod
    def _compare_epoch(cls, epoch: Any) -> bool:
        """End the use of the cached values and return True when *epoch* is not the one they belong to.

        An epoch that could not be read changes nothing: the values stay until their TTL. Whoever
        notices the change handles all of them. They expire and are not dropped: ``get`` answers an
        expired value only on the event loop of a started server, while the background thread reads it,
        so the loop goes from the old values to the new ones and not through the defaults.
        """
        with cls._lock:
            if epoch is FETCH_FAILED or epoch == cls._seen_epoch:
                return False
            cls._expire_values()
            cls._seen_epoch = epoch
            if cls._serving:
                for key in cls._cache:
                    cls._request_read(key)
            return True

    @classmethod
    def _request_read(cls, key: str) -> bool:
        """Have the background thread read *key*; False when it cannot now."""
        if not cls._can_read_in_background():
            return False
        cls._refresher.request(key)
        return True

    @classmethod
    def _expired_while_refreshing(cls, key: str) -> Any:
        """Request a background read of *key*; its last known value meanwhile, None when there is none.

        When the read cannot be requested nothing expired is served: the answer is then the same env
        or default that ``get`` gives off the event loop.
        """
        with cls._lock:
            expired = cls._cache.get(key)
        return expired if cls._request_read(key) else None

    @classmethod
    def _read_in_background(cls, key: str) -> None:
        """What the background thread does with one requested key."""
        if key == EPOCH_KEY:
            cls._compare_epoch(cls._fetch_answer(EPOCH_KEY))
        else:
            cls._fetch_and_absorb(key)

    @classmethod
    def _read_from_redis(cls, keys: Iterable[str], stop: threading.Event) -> bool:
        """Cache Redis' answer for each of *keys*; False when a read failed or *stop* was set before the end.

        Going on after a failure would wait for one socket timeout per key. *stop* is for a Redis that
        answers slowly: a shutdown waits for this thread.
        """
        for key in keys:
            if stop.is_set():
                return False
            generation = cls._generation
            fetched = cls._fetch_answer(key)
            if fetched is FETCH_FAILED:
                logger.warning("Startup config read stopped: Redis gave no usable answer for %s", key)
                return False
            if key == EPOCH_KEY:
                cls._compare_epoch(fetched)
                continue
            cls._absorb_fetch(key, fetched, cls._store_miss, generation)
        return True

    @classmethod
    def _startup_order(cls, keys: Iterable[str]) -> "list[str]":
        """The cached keys and *keys*, without the routing keys, in the order the start reads them.

        First the expired values, then what has not been read, then what Redis answered within the TTL.
        """

        def rank(key: str) -> int:
            if cls._is_cache_valid(key) or cls._is_miss_valid(key):
                return 2
            return 0 if key in cls._cache else 1

        with cls._lock:
            wanted = dict.fromkeys((*cls._cache, *keys))
            return sorted((key for key in wanted if key not in _ROUTING_KEYS), key=rank)

    @classmethod
    async def start_serving(cls) -> None:
        """Read every known key once, then stop waiting for Redis on event loops (#18998).

        Called when the server is about to take requests. Until then nothing waits behind the loop,
        and a module or router that keeps the first value it reads must get Redis' answer.

        The epoch and the routing keys are always waited for: until Redis answered or failed, which the
        Redis client's own timeouts and retries bound, not a limit here. If it failed a router keeps
        the defaults, as it did before. The epoch comes first, so an old clear is not taken for a new
        one that ends the use of these values. The other keys (:meth:`_startup_order`) get
        ``REDIS_ACQUIRE_TIMEOUT_SECONDS``. One not read by then is read on first use, which gets the
        value read before, env or the defaults.
        """
        from config.registry_defaults import REGISTRY_DEFAULTS

        stop = threading.Event()
        try:
            if await asyncio.to_thread(cls._read_from_redis, (EPOCH_KEY, *_ROUTING_KEYS), stop):
                reading = asyncio.to_thread(cls._read_from_redis, cls._startup_order(REGISTRY_DEFAULTS), stop)
                await asyncio.wait_for(reading, REDIS_ACQUIRE_TIMEOUT_SECONDS)
        except TimeoutError:
            logger.warning("Redis is slow: the server starts before every default config key was read from it")
        finally:
            stop.set()
        cls._serving = True

    @classmethod
    def _reset_after_fork(cls) -> None:
        """A forked child has none of the parent's threads, so a lock one of them held never opens."""
        cls._lock = threading.RLock()
        cls._connect_lock = threading.RLock()
        cls._refresher.reset_after_fork()
        cls._serving = False

    @classmethod
    def _drop_expired(cls, key: str) -> None:
        """Forget *key*'s value if it expired: Redis did not confirm it, so it is not served again."""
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

        ``FETCH_FAILED`` (Redis could not answer) is never remembered; ``None``
        (Redis answered, holds nothing) is, through *remember_miss*. An answer to a read
        that began before the cache was last dropped (*generation*) is used, not cached.
        """
        with cls._lock:  # one step with the check: a clear in between would be undone
            if fetched is FETCH_FAILED:
                cls._drop_expired(key)
                return None
            if generation != cls._generation:
                return fetched
            if fetched is None:
                remember_miss(key)
                return None
            cls._update_cache(key, fetched)
            return fetched

    @classmethod
    def _resolve_without_redis(cls, key: str, default: Any, remember: bool = True) -> Any:
        """Env var, then registry default, then the caller's default."""
        # AUTOBOT_REDIS_HOST format
        env_key = f"AUTOBOT_{key.upper().replace('.', '_')}"
        env_value = os.getenv(env_key)  # ssot-config-exempt: dynamic config key lookup
        if env_value is not None:
            if remember:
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
            cls._drop_expired(key)
            return
        cls._store_miss(key)

    @classmethod
    def _store_miss(cls, key: str) -> None:
        """Record that a Redis client answered and holds nothing for *key*, and forget its old value."""
        with cls._lock:
            cls._cache.pop(key, None)
            cls._cache_timestamps.pop(key, None)
            cls._miss_timestamps[key] = _now()
            cls._start_epoch_clock()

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
            cls._start_epoch_clock()

    @classmethod
    def _start_epoch_clock(cls) -> None:
        """Count the epoch check interval from the first answer cached. Hold ``_lock``."""
        if cls._epoch_checked_at is None:
            cls._epoch_checked_at = _now()

    @classmethod
    def clear_cache(cls) -> None:
        """Clear this process's cached values; :meth:`invalidate_all_processes` reaches the others."""
        with cls._lock:
            cls._expire_values()
            cls._cache.clear()
            cls._seen_epoch = None
            cls._epoch_checked_at = None
            cls._redis_client = None
            # Issue #12674: also drop the failed-connect backoff so a cleared
            # registry re-probes Redis immediately instead of staying degraded.
            cls._redis_retry_after = 0.0

    @classmethod
    def _expire_values(cls) -> None:
        """End the TTL of every cached value and miss. Hold ``_lock``."""
        cls._generation += 1
        cls._cache_timestamps.clear()
        cls._miss_timestamps.clear()

    @classmethod
    async def invalidate_all_processes(cls) -> bool:
        """Clear this process's cache and make every other process drop its own (#22488).

        Replaces the shared epoch, then reads this process's known keys again; another process that
        serves cached values compares the epoch at most ``EPOCH_CHECK_SECONDS`` later. False when Redis
        did not take the new epoch: then only this process was cleared, and the others keep their
        values until the TTL.
        """
        epoch = uuid.uuid4().hex
        cls._redis_retry_after = 0.0  # an admin asked: dial even if the last connect just failed
        try:
            client = await cls._aget_redis()
            if client is None:
                raise ConnectionError("no Redis client")
            await client.set(f"{REDIS_CONFIG_PREFIX}{EPOCH_KEY}", epoch)
        except Exception as e:
            logger.warning("Config cache clear did not reach the other processes: %s", e)
            cls.clear_cache()
            return False
        with cls._lock:
            known = list(cls._cache)
        cls._compare_epoch(epoch)
        for key in known:
            await cls.aget(key)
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

            cls._store_written(key, value)
            return True
        except Exception as e:
            logger.warning("Config set failed for %s: %s", key, e)
            cls._store_written(key, value)  # Still cache locally
            return False

    @classmethod
    def _store_written(cls, key: str, value: Any) -> None:
        """Cache a value just written; a read already under way must not replace it."""
        with cls._lock:
            cls._generation += 1
            cls._update_cache(key, value)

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
            cls._generation += 1
            if key in cls._cache:
                del cls._cache[key]
            if key in cls._cache_timestamps:
                del cls._cache_timestamps[key]
            cls._miss_timestamps.pop(key, None)

        return cls.get(key)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=ConfigRegistry._reset_after_fork)
