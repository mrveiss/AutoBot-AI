# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for #11449: async pool creation must not serialize callers under the
global lock, and an empty Redis host must fail fast as a configuration error
instead of burning the exponential-backoff retry budget."""

import asyncio
from types import SimpleNamespace

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.redis_management.connection_manager import (
    RedisConfigurationError,
    RedisConnectionManager,
)
from autobot_shared.redis_management.loop_pools import LoopPools
from autobot_shared.single_flight import SingleFlight


def _bare_manager() -> RedisConnectionManager:
    """Manager instance with only the pool-registry state initialised —
    avoids the full config/circuit-breaker boot in __init__."""
    m = object.__new__(RedisConnectionManager)
    m._async_pools = LoopPools()
    m._async_pool_builds = SingleFlight()
    m._configs = {}
    return m


def _stored(m: RedisConnectionManager):
    """The "main" pool stored for the running loop."""
    return m._async_pools.get(asyncio.get_running_loop(), "main")


def _bare_validate_manager() -> RedisConnectionManager:
    """Manager instance with the state _validate_config_host/
    _open_circuit_for_config_error touch (#14299: it stopped being a
    staticmethod so it could log the config error once instead of on every
    call — see _open_circuit_for_config_error)."""
    m = object.__new__(RedisConnectionManager)
    m._config_broken = set()
    m._circuit_open = {}
    m._states = {}
    m._failure_counts = {}
    m._last_failure_times = {}
    m._metrics = {}
    return m


class TestValidateConfigHost:
    def test_empty_host_raises_configuration_error(self):
        cfg = SimpleNamespace(host="")
        with pytest.raises(RedisConfigurationError):
            _bare_validate_manager()._validate_config_host("main", cfg)

    def test_blank_host_raises_configuration_error(self):
        cfg = SimpleNamespace(host="   ")
        with pytest.raises(RedisConfigurationError):
            _bare_validate_manager()._validate_config_host("main", cfg)

    def test_none_host_raises_configuration_error(self):
        cfg = SimpleNamespace(host=None)
        with pytest.raises(RedisConfigurationError):
            _bare_validate_manager()._validate_config_host("main", cfg)

    def test_valid_host_passes(self):
        cfg = SimpleNamespace(host="127.0.0.1")
        _bare_validate_manager()._validate_config_host("main", cfg)  # no raise

    def test_repeated_empty_host_opens_circuit_once_not_every_call(self):
        """#14299: a config error must log/open the circuit ONCE, then every
        later call short-circuits without re-deriving or re-logging."""
        cfg = SimpleNamespace(host="")
        manager = _bare_validate_manager()

        for _ in range(5):
            with pytest.raises(RedisConfigurationError):
                manager._validate_config_host("main", cfg)

        assert manager._failure_counts["main"] == 1, (
            "5 calls raised the same permanent config error — only the FIRST "
            "may record a failure, or the breaker cycles exactly the noisy "
            "way #14299 reports"
        )
        assert manager._circuit_open["main"] is True
        assert manager._check_circuit_breaker("main") is True
        assert "main" in manager._config_broken

    def test_configuration_error_is_not_retryable_connection_error(self):
        """The retry mechanism keys on ConnectionError/TimeoutError — the
        config error must match neither the builtin nor redis-py's
        ConnectionError (which shadows the builtin in the module) (#11449)."""
        from redis.exceptions import ConnectionError as _RedisCE

        assert not issubclass(RedisConfigurationError, ConnectionError)
        assert not issubclass(RedisConfigurationError, _RedisCE)
        assert issubclass(RedisConfigurationError, ValueError)


class TestEnsureAsyncPoolLockScope:
    @pytest.mark.asyncio
    async def test_concurrent_callers_share_one_creation(self):
        m = _bare_manager()
        calls = {"n": 0}
        pool = object()

        async def _slow_create(name, decode_responses=None):
            calls["n"] += 1
            await asyncio.sleep(0.1)
            return pool

        m._create_async_pool = _slow_create
        await asyncio.gather(*[m._ensure_async_pool_exists("main") for _ in range(5)])
        assert calls["n"] == 1, "creation must run once for concurrent callers"
        assert _stored(m) is pool
        assert m._async_pool_builds.current((asyncio.get_running_loop(), "main")) is None

    @pytest.mark.asyncio
    async def test_deadline_cancelled_caller_does_not_kill_creation(self):
        """A caller cancelled by its own asyncio.wait_for must not cancel the
        shared creation for everyone else (#11449)."""
        m = _bare_manager()
        pool = object()

        async def _slow_create(name, decode_responses=None):
            await asyncio.sleep(0.2)
            return pool

        m._create_async_pool = _slow_create
        patient = asyncio.ensure_future(m._ensure_async_pool_exists("main"))
        await asyncio.sleep(0.01)  # let the creation task start
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(m._ensure_async_pool_exists("main"), timeout=0.05)
        await patient  # the patient caller still completes
        assert _stored(m) is pool

    @pytest.mark.asyncio
    async def test_a_slow_build_does_not_block_another_database(self):
        """Pre-#11449 one lock was held for the whole retry sequence."""
        m = _bare_manager()
        release = asyncio.Event()

        async def _create(name, decode_responses=None):
            if name == "main":
                await release.wait()
            return object()

        m._create_async_pool = _create
        slow = asyncio.ensure_future(m._ensure_async_pool_exists("main"))
        await asyncio.wait_for(m._ensure_async_pool_exists("cache"), timeout=5)
        assert not slow.done()
        release.set()
        await slow

    @pytest.mark.asyncio
    async def test_failed_creation_propagates_and_allows_retry(self):
        m = _bare_manager()
        attempts = {"n": 0}
        pool = object()

        async def _flaky_create(name, decode_responses=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RedisConfigurationError("empty host")
            return pool

        m._create_async_pool = _flaky_create
        with pytest.raises(RedisConfigurationError):
            await m._ensure_async_pool_exists("main")
        assert _stored(m) is None
        await m._ensure_async_pool_exists("main")  # retry succeeds
        assert _stored(m) is pool
        assert attempts["n"] == 2

    @pytest.mark.asyncio
    async def test_a_build_nobody_waited_out_stores_its_pool(self):
        """The finished build's pool is kept, so no duplicate is built (#11451)."""
        m = _bare_manager()
        pool = object()
        release = asyncio.Event()
        calls = []

        async def _create(name, decode_responses=None):
            calls.append(name)
            await release.wait()
            return pool

        m._create_async_pool = _create
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(m._ensure_async_pool_exists("main"), timeout=0.01)
        release.set()
        await eventually(lambda: _stored(m) is not None)
        assert await m._ensure_async_pool_exists("main") is pool
        assert calls == ["main"]
