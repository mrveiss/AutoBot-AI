# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Redis clients that feed the operation-latency histogram (#18998).

``RedisConnectionManager`` builds every sync and async client the shared
``get_redis_client`` hands out, so subclassing the client class there puts the
timing at the one place every command passes (``execute_command``).

Labels are ``database`` (a validated name) and ``operation`` (the Redis command
name, never a key), so cardinality is bounded by the command set. A metrics
failure is swallowed: it must never break a Redis call.
"""

import logging
import time
from typing import Any

import redis
import redis.asyncio as async_redis

logger = logging.getLogger(__name__)

# Longest command name used as a label; guards a malformed first argument.
_MAX_OPERATION_LABEL_LEN = 32
_UNKNOWN_OPERATION = "unknown"


def operation_label(args: tuple) -> str:
    """Bounded label for the command in *args*: the command name, lower-cased, never a key."""
    if not args:
        return _UNKNOWN_OPERATION
    name = args[0]
    if isinstance(name, bytes):
        name = name.decode("utf-8", "replace")
    if not isinstance(name, str) or not name:
        return _UNKNOWN_OPERATION
    return name.lower()[:_MAX_OPERATION_LABEL_LEN]


def record_operation_safely(database: str, args: tuple, started: float, success: bool) -> None:
    """Observe one Redis command's latency; never raises (precedent: record_audit_write_failure_safely)."""
    try:
        from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

        get_metrics_manager().record_redis_operation(
            database, operation_label(args), time.perf_counter() - started, success
        )
    except Exception as exc:  # nosec B110  # a metrics failure must never break a Redis call
        logger.debug("redis operation metric could not be recorded: %s", exc)


class InstrumentedRedis(redis.Redis):
    """Sync client that times every command into the Redis latency histogram."""

    def __init__(self, *args: Any, metrics_database: str = "main", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._metrics_database = metrics_database

    def client(self) -> "InstrumentedRedis":
        """Single-connection copy that keeps this client's metrics database label."""
        return self.__class__(
            connection_pool=self.connection_pool,
            single_connection_client=True,
            metrics_database=self._metrics_database,
        )

    def execute_command(self, *args: Any, **options: Any) -> Any:
        started = time.perf_counter()
        try:
            result = super().execute_command(*args, **options)
        except Exception:
            record_operation_safely(self._metrics_database, args, started, False)
            raise
        record_operation_safely(self._metrics_database, args, started, True)
        return result


class InstrumentedAsyncRedis(async_redis.Redis):
    """Async client that times every command into the Redis latency histogram."""

    def __init__(self, *args: Any, metrics_database: str = "main", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._metrics_database = metrics_database

    def client(self) -> "InstrumentedAsyncRedis":
        """Single-connection copy that keeps this client's metrics database label."""
        return self.__class__(
            connection_pool=self.connection_pool,
            single_connection_client=True,
            metrics_database=self._metrics_database,
        )

    async def execute_command(self, *args: Any, **options: Any) -> Any:
        started = time.perf_counter()
        try:
            result = await super().execute_command(*args, **options)
        except Exception:
            record_operation_safely(self._metrics_database, args, started, False)
            raise
        record_operation_safely(self._metrics_database, args, started, True)
        return result
