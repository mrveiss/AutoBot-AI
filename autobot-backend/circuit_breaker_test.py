# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for Circuit Breaker - Issue #712."""

import time

import pytest

from autobot_shared.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitBreakerManager,
    CircuitBreakerOpenError,
    CircuitState,
    circuit_breaker_async,
    circuit_breaker_sync,
    protected_database_call,
    protected_llm_call,
    protected_network_call,
)


class TestCircuitBreakerConfig:
    """Tests for CircuitBreakerConfig."""

    def test_default_values(self):
        config = CircuitBreakerConfig()
        assert config.failure_threshold > 0
        assert config.recovery_timeout > 0

    def test_custom_values(self):
        config = CircuitBreakerConfig(failure_threshold=10, recovery_timeout=120.0)
        assert config.failure_threshold == 10
        assert config.recovery_timeout == 120.0


class TestCircuitBreaker:
    """Tests for CircuitBreaker class."""

    def test_initial_state_closed(self):
        cb = CircuitBreaker("test_svc")
        assert cb.state == CircuitState.CLOSED
        assert cb.failure_count == 0

    def test_transition_to_open(self):
        config = CircuitBreakerConfig(failure_threshold=3)
        cb = CircuitBreaker("test_svc", config)
        for _ in range(3):
            cb._record_failure(0.1, ConnectionError("test"))
        assert cb.state == CircuitState.OPEN

    def test_transition_to_half_open(self):
        config = CircuitBreakerConfig(recovery_timeout=0.1)
        cb = CircuitBreaker("test_svc", config)
        cb.state = CircuitState.OPEN
        cb.last_failure_time = time.time() - 1
        assert cb._can_execute() is True
        assert cb.state == CircuitState.HALF_OPEN

    def test_transition_to_closed(self):
        config = CircuitBreakerConfig(success_threshold=2)
        cb = CircuitBreaker("test_svc", config)
        cb.state = CircuitState.HALF_OPEN
        cb._record_success(0.1)
        cb._record_success(0.1)
        assert cb.state == CircuitState.CLOSED

    def test_failure_in_half_open(self):
        cb = CircuitBreaker("test_svc")
        cb.state = CircuitState.HALF_OPEN
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.state == CircuitState.OPEN

    def test_reset(self):
        cb = CircuitBreaker("test_svc")
        cb.state = CircuitState.OPEN
        cb.failure_count = 10
        cb.reset()
        assert cb.state == CircuitState.CLOSED
        assert cb.failure_count == 0

    def test_get_state(self):
        cb = CircuitBreaker("test_svc")
        state = cb.get_state()
        assert state["name"] == "test_svc"
        assert "stats" in state

    def test_reset_on_success_true_fully_resets(self):
        """Test reset_on_success=True (default): failure_count resets to 0 on success in CLOSED."""
        config = CircuitBreakerConfig(failure_threshold=5, reset_on_success=True)
        cb = CircuitBreaker("test_svc", config)
        # Accumulate 3 failures (below threshold)
        for _ in range(3):
            cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 3
        assert cb.state == CircuitState.CLOSED
        # Record one success
        cb._record_success(0.1)
        # failure_count should be fully reset to 0
        assert cb.failure_count == 0
        assert cb.state == CircuitState.CLOSED

    def test_reset_on_success_false_decrements(self):
        """Test reset_on_success=False (legacy): failure_count decrements by 1 on success in CLOSED."""
        config = CircuitBreakerConfig(failure_threshold=5, reset_on_success=False)
        cb = CircuitBreaker("test_svc", config)
        # Accumulate 3 failures (below threshold)
        for _ in range(3):
            cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 3
        assert cb.state == CircuitState.CLOSED
        # Record one success
        cb._record_success(0.1)
        # failure_count should decrement by 1
        assert cb.failure_count == 2
        assert cb.state == CircuitState.CLOSED
        # Record another success
        cb._record_success(0.1)
        # failure_count should decrement again
        assert cb.failure_count == 1

    def test_transient_failure_pattern_reset_mode(self):
        """Transient pattern fail-fail-success-fail with reset_on_success=True: count is 1 at end."""
        config = CircuitBreakerConfig(failure_threshold=5, reset_on_success=True)
        cb = CircuitBreaker("test_svc", config)
        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 2
        cb._record_success(0.1)
        assert cb.failure_count == 0
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 1
        assert cb.state == CircuitState.CLOSED

    def test_transient_failure_pattern_decrement_mode(self):
        """Transient pattern fail-fail-success-fail with reset_on_success=False: count is 2 at end."""
        config = CircuitBreakerConfig(failure_threshold=5, reset_on_success=False)
        cb = CircuitBreaker("test_svc", config)
        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 2
        cb._record_success(0.1)
        assert cb.failure_count == 1
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 2
        assert cb.state == CircuitState.CLOSED


class TestCircuitBreakerAsync:
    """Tests for async operations."""

    @pytest.mark.asyncio
    async def test_success(self):
        cb = CircuitBreaker("async_svc")

        async def func():
            return "ok"

        result = await cb.call_async(func)
        assert result == "ok"

    @pytest.mark.asyncio
    async def test_failure(self):
        cb = CircuitBreaker("async_fail_svc")

        async def func():
            raise ConnectionError("fail")

        with pytest.raises(ConnectionError):
            await cb.call_async(func)
        assert cb.failure_count == 1

    @pytest.mark.asyncio
    async def test_blocked_when_open(self):
        config = CircuitBreakerConfig(recovery_timeout=60.0)
        cb = CircuitBreaker("blocked_svc", config)
        cb.state = CircuitState.OPEN
        cb.last_failure_time = time.time()
        cb.failure_count = 5

        async def func():
            return "ok"

        with pytest.raises(CircuitBreakerOpenError):
            await cb.call_async(func)


class TestCircuitBreakerSync:
    """Tests for sync operations."""

    def test_success(self):
        cb = CircuitBreaker("sync_svc")

        def func():
            return "ok"

        assert cb.call_sync(func) == "ok"

    def test_failure(self):
        cb = CircuitBreaker("sync_fail_svc")

        def func():
            raise ConnectionError("fail")

        with pytest.raises(ConnectionError):
            cb.call_sync(func)


class TestCircuitBreakerManager:
    """Tests for CircuitBreakerManager."""

    def test_create_and_get(self):
        mgr = CircuitBreakerManager()
        cb1 = mgr.get_circuit_breaker("svc1")
        cb2 = mgr.get_circuit_breaker("svc1")
        assert cb1 is cb2

    def test_reset_all(self):
        mgr = CircuitBreakerManager()
        cb = mgr.get_circuit_breaker("svc2")
        cb.failure_count = 5
        mgr.reset_all_circuit_breakers()
        assert cb.failure_count == 0


class TestDecorators:
    """Tests for decorators."""

    @pytest.mark.asyncio
    async def test_async_decorator(self):
        @circuit_breaker_async("dec_async_svc")
        async def func():
            return "decorated"

        assert await func() == "decorated"
        assert hasattr(func, "circuit_breaker")

    def test_sync_decorator(self):
        @circuit_breaker_sync("dec_sync_svc")
        def func():
            return "decorated"

        assert func() == "decorated"


class TestProtectedCalls:
    """Tests for protected call functions."""

    @pytest.mark.asyncio
    async def test_protected_llm(self):
        async def llm():
            return "response"

        assert await protected_llm_call(llm) == "response"

    @pytest.mark.asyncio
    async def test_protected_db(self):
        async def db():
            return "data"

        assert await protected_database_call(db) == "data"

    @pytest.mark.asyncio
    async def test_protected_network(self):
        async def net():
            return "result"

        assert await protected_network_call(net) == "result"


class TestResetOnSuccess:
    """Tests for reset_on_success feature (Issue #9293)."""

    def test_reset_on_success_enabled_default(self):
        """With reset_on_success=True (default), any success in CLOSED state resets failure_count to 0."""
        config = CircuitBreakerConfig(failure_threshold=5)
        assert config.reset_on_success is True  # Verify default

        cb = CircuitBreaker("reset_test", config)

        # Accumulate 3 failures
        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 3
        assert cb.state == CircuitState.CLOSED

        # One success should reset to 0
        cb._record_success(0.1)
        assert cb.failure_count == 0, "reset_on_success=True should reset failure_count to 0"

    def test_reset_on_success_disabled_legacy(self):
        """With reset_on_success=False, success in CLOSED state decrements failure_count by 1 (legacy)."""
        config = CircuitBreakerConfig(failure_threshold=5, reset_on_success=False)
        cb = CircuitBreaker("legacy_reset_test", config)

        # Accumulate 3 failures
        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 3

        # Success should decrement by 1
        cb._record_success(0.1)
        assert cb.failure_count == 2, "reset_on_success=False should decrement failure_count by 1"

        # Another success
        cb._record_success(0.1)
        assert cb.failure_count == 1

        # Another success
        cb._record_success(0.1)
        assert cb.failure_count == 0

    def test_reset_prevents_false_lockout(self):
        """Reset on success prevents gradual lockout from intermittent failures."""
        config = CircuitBreakerConfig(failure_threshold=3, reset_on_success=True)
        cb = CircuitBreaker("intermittent_test", config)

        # Simulate intermittent pattern: fail-fail-success-fail-fail-success
        # With reset_on_success=True, this should NOT open the circuit
        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 2

        cb._record_success(0.1)  # Resets to 0
        assert cb.failure_count == 0

        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 2
        assert cb.state == CircuitState.CLOSED, "Circuit should remain CLOSED with intermittent pattern"

        cb._record_success(0.1)  # Resets to 0 again
        assert cb.failure_count == 0

    def test_legacy_mode_accumulates_failures(self):
        """Legacy mode (reset_on_success=False) accumulates failures even with successes."""
        config = CircuitBreakerConfig(failure_threshold=3, reset_on_success=False)
        cb = CircuitBreaker("legacy_accumulate_test", config)

        # Same pattern: fail-fail-success-fail-fail-success
        # With reset_on_success=False, failures accumulate toward threshold
        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 2

        cb._record_success(0.1)  # Decrements to 1
        assert cb.failure_count == 1

        cb._record_failure(0.1, ConnectionError("test"))
        cb._record_failure(0.1, ConnectionError("test"))
        assert cb.failure_count == 3
        assert cb.state == CircuitState.OPEN, "Legacy mode should open after net failures reach threshold"
