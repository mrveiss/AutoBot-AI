# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How ``ConfigRegistry`` reaches Redis: the clients, the failed-connect backoff, one key's GET."""

import asyncio
import logging  # stdlib: config is on the logging-manager init path (GH#7765)
import sys
import threading
import time
from typing import Any

from autobot_shared.env_utils import env_float, env_float_clamped
from autobot_shared.redis_utils import decode_redis_value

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

# Returned by _fetch_from_redis when Redis could not answer (the GET raised), as opposed to
# None, which means Redis answered and holds nothing. Only the latter may be remembered.
FETCH_FAILED = object()

_CLIENT_MODULE = "autobot_shared.redis_client"


class RegistryRedis:
    """The Redis tier of ``config.registry.ConfigRegistry``, its only subclass."""

    _redis_client = None
    # Held while dialling Redis. Not ``_lock``: a background dial must not make a cache read on the
    # event loop wait. Re-entrant, because a dial can read config through this registry (#12647).
    _connect_lock = threading.RLock()
    # Issue #12674: monotonic deadline before which _get_redis() skips dialling
    # Redis because the previous connect attempt failed.
    _redis_retry_after: float = 0.0

    @classmethod
    def _fetch_from_redis(cls, key: str) -> "str | None | object":
        """Fetch value from Redis.

        Returns the value, ``None`` when Redis answered and holds nothing, or
        ``FETCH_FAILED`` when the GET raised (never remembered as a miss).
        """
        try:
            redis_client = cls._get_redis()
            if redis_client is None:
                return None
            return cls._decoded(redis_client.get(f"{REDIS_CONFIG_PREFIX}{key}"))
        except Exception as e:
            logger.debug("Redis fetch failed for %s: %s", key, e)
            return FETCH_FAILED

    @classmethod
    async def _afetch_from_redis(cls, key: str) -> "str | None | object":
        """Async twin of ``_fetch_from_redis`` (#18998): same result contract.

        No client (outage, backoff window) is ``FETCH_FAILED`` here: it must not be
        remembered as a miss, exactly as the sync path's no-client guard.
        """
        try:
            redis_client = await cls._aget_redis()
            if redis_client is None:
                return FETCH_FAILED
            return cls._decoded(await redis_client.get(f"{REDIS_CONFIG_PREFIX}{key}"))
        except Exception as e:
            logger.debug("Async Redis fetch failed for %s: %s", key, e)
            return FETCH_FAILED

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
    def _can_read_in_background(cls) -> bool:
        """Whether another thread may read Redis now: with the client there is, or by dialling one.

        No dial during the failed-connect backoff, which a failed async connect arms too, and none
        while the client module is still importing: the thread would wait on the import while holding
        the connect lock.
        """
        if cls._redis_client is not None:
            return True
        if time.monotonic() < cls._redis_retry_after:
            return False
        return hasattr(sys.modules.get(_CLIENT_MODULE), "get_redis_client")
