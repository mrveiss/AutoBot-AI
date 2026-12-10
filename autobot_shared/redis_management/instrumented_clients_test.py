# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Redis clients feed the operation-latency histogram (#18998 AC4)."""

import asyncio
import types
from unittest.mock import patch

import pytest
import redis
import redis.asyncio as async_redis

from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager
from autobot_shared.redis_management.instrumented_clients import (
    InstrumentedAsyncRedis,
    InstrumentedRedis,
    operation_label,
)

_COUNT = "autobot_redis_operation_latency_seconds_count"


def _observed(database: str, operation: str) -> float:
    labels = {"database": database, "operation": operation}
    return get_metrics_manager().registry.get_sample_value(_COUNT, labels) or 0.0


class _Pool(redis.ConnectionPool):
    """Never dials: the command layer is replaced under test.

    ``client()`` builds a single-connection copy whose constructor checks a connection out of the pool; the stock
    ``get_connection`` connects it, so hand out an inert stand-in instead.
    """

    def get_connection(self, *args, **kwargs):
        return types.SimpleNamespace(credential_provider=None)

    def release(self, connection):
        return None


def test_a_sync_command_observes_the_histogram_with_the_command_name_not_the_key():
    before = _observed("db18998", "get")
    with patch.object(redis.Redis, "execute_command", return_value=b"v"):
        client = InstrumentedRedis(connection_pool=_Pool(), metrics_database="db18998")
        assert client.execute_command("GET", "secret:user:42") == b"v"
    assert _observed("db18998", "get") == before + 1
    assert (
        get_metrics_manager().registry.get_sample_value(_COUNT, {"database": "db18998", "operation": "secret:user:42"})
        is None
    )


def test_an_async_command_observes_the_histogram():
    async def _ok(self, *args, **options):
        return 1

    before = _observed("db18998", "incr")
    with patch.object(async_redis.Redis, "execute_command", _ok):
        client = InstrumentedAsyncRedis(connection_pool=async_redis.ConnectionPool(), metrics_database="db18998")
        assert asyncio.run(client.execute_command("INCR", "k")) == 1
    assert _observed("db18998", "incr") == before + 1


def test_client_copies_keep_their_metrics_database_label():
    async def _ok(self, *args, **options):
        return 1

    before_sync = _observed("analytics18998", "get")
    with patch.object(redis.Redis, "execute_command", return_value=b"v"):
        copy = InstrumentedRedis(connection_pool=_Pool(), metrics_database="analytics18998").client()
        copy.execute_command("GET", "k")
    assert _observed("analytics18998", "get") == before_sync + 1

    before_async = _observed("analytics18998", "incr")
    with patch.object(async_redis.Redis, "execute_command", _ok):
        base = InstrumentedAsyncRedis(connection_pool=async_redis.ConnectionPool(), metrics_database="analytics18998")
        asyncio.run(base.client().execute_command("INCR", "k"))
    assert _observed("analytics18998", "incr") == before_async + 1


def test_a_failed_command_still_raises_and_does_not_observe_latency():
    before = _observed("db18998", "hget")
    with patch.object(redis.Redis, "execute_command", side_effect=redis.ConnectionError("down")):
        client = InstrumentedRedis(connection_pool=_Pool(), metrics_database="db18998")
        with pytest.raises(redis.ConnectionError):
            client.execute_command("HGET", "k", "f")
    assert _observed("db18998", "hget") == before


def test_a_metrics_failure_never_breaks_the_redis_call():
    with patch.object(redis.Redis, "execute_command", return_value="PONG"):
        client = InstrumentedRedis(connection_pool=_Pool(), metrics_database="db18998")
        with patch(
            "autobot_shared.monitoring.prometheus_metrics.get_metrics_manager", side_effect=RuntimeError("metrics down")
        ):
            assert client.execute_command("PING") == "PONG"


def test_the_manager_builds_instrumented_clients():
    """Reverting either construction site in ``RedisConnectionManager`` back to the bare client class leaves
    the histogram unfed."""
    import inspect

    from autobot_shared.redis_management import connection_manager as cm

    source = inspect.getsource(cm.RedisConnectionManager)
    assert "InstrumentedRedis(connection_pool=pool" in source
    assert "InstrumentedAsyncRedis(connection_pool=pool" in source


@pytest.mark.parametrize(
    "args,expected",
    [((b"SET", "k"), "set"), (("GeT",), "get"), ((), "unknown"), ((5,), "unknown"), (("x" * 99,), "x" * 32)],
)
def test_operation_label_is_bounded(args, expected):
    assert operation_label(args) == expected
