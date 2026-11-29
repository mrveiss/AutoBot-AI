# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for the BaseProvider completion circuit breaker (GH#11488).

``_chat_completion_impl`` must not raise (errors travel via
``LLMResponse.error``), so breaker accounting happens in
``BaseProvider._guarded_completion``: error responses count as failures,
rate-limit errors are exempt (owned by the GH#8502 backoff handler), and an
open breaker fails fast without invoking the provider.
"""

import re
from pathlib import Path
from typing import AsyncIterator, List

import pytest

from circuit_breaker import get_circuit_breaker_manager
from constants import CircuitBreakerDefaults

from .base_provider import BaseProvider
from .models import LLMRequest, LLMResponse


@pytest.fixture(autouse=True)
def _clean_test_breakers():
    """Drop cbtest-* breakers from the process-wide manager after each test."""
    yield
    manager = get_circuit_breaker_manager()
    for name in [n for n in manager.circuit_breakers if n.startswith("cbtest-")]:
        del manager.circuit_breakers[name]


def _request() -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}])


class _ScriptedProvider(BaseProvider):
    """Provider whose _chat_completion_impl replays a scripted response list."""

    def __init__(self, name: str, responses: List[LLMResponse]) -> None:
        super().__init__({})
        self.provider_name = name
        self._responses = list(responses)
        self.impl_calls = 0

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        self.impl_calls += 1
        return self._responses.pop(0)

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        yield ""

    async def is_available(self) -> bool:
        return True

    async def list_models(self) -> List[str]:
        return []


def _ok(provider: str) -> LLMResponse:
    return LLMResponse(content="ok", provider=provider)


def _err(provider: str, error: str = "connection refused") -> LLMResponse:
    return LLMResponse(content="", provider=provider, error=error)


class TestGuardedCompletion:
    """Breaker accounting through _guarded_completion."""

    async def test_success_passes_through(self):
        provider = _ScriptedProvider("cbtest-success", [_ok("cbtest-success")])
        response = await provider._guarded_completion(_request())
        assert response.error is None
        assert response.content == "ok"
        assert provider.impl_calls == 1

    async def test_error_responses_open_breaker_and_fail_fast(self):
        threshold = CircuitBreakerDefaults.LLM_FAILURE_THRESHOLD
        provider = _ScriptedProvider(
            "cbtest-open",
            [_err("cbtest-open")] * threshold + [_ok("cbtest-open")],
        )

        for _ in range(threshold):
            response = await provider._guarded_completion(_request())
            assert response.error == "connection refused"  # original error preserved

        # Breaker is now open: fail fast, provider impl NOT invoked.
        blocked = await provider._guarded_completion(_request())
        assert blocked.error is not None
        assert "circuit breaker open" in blocked.error
        assert provider.impl_calls == threshold

    async def test_rate_limit_errors_do_not_trip_breaker(self):
        threshold = CircuitBreakerDefaults.LLM_FAILURE_THRESHOLD
        rate_limited = [_err("cbtest-ratelimit", "HTTP 429: rate limit exceeded")] * (threshold + 1)
        provider = _ScriptedProvider("cbtest-ratelimit", rate_limited + [_ok("cbtest-ratelimit")])

        for _ in range(threshold + 1):
            response = await provider._guarded_completion(_request())
            assert "rate limit" in response.error

        # Still closed: the next call reaches the provider implementation.
        response = await provider._guarded_completion(_request())
        assert response.error is None
        assert provider.impl_calls == threshold + 2

    async def test_plan_limit_429_counts_against_breaker(self):
        """A 429 naming a plan limit is BILLING, not a throttle: the provider is unusable, so it trips (#20380)."""
        threshold = CircuitBreakerDefaults.LLM_FAILURE_THRESHOLD
        billing = _err("cbtest-billing", "HTTP 429: you exceeded your current quota, check your plan limit")
        provider = _ScriptedProvider("cbtest-billing", [billing] * threshold + [_ok("cbtest-billing")])

        for _ in range(threshold):
            await provider._guarded_completion(_request())

        blocked = await provider._guarded_completion(_request())
        assert "circuit breaker open" in blocked.error
        assert provider.impl_calls == threshold

    async def test_success_resets_failure_count(self):
        threshold = CircuitBreakerDefaults.LLM_FAILURE_THRESHOLD
        script = [_err("cbtest-reset")] * (threshold - 1) + [_ok("cbtest-reset")] + [_err("cbtest-reset")]
        provider = _ScriptedProvider("cbtest-reset", script)

        for _ in range(len(script)):
            await provider._guarded_completion(_request())

        # threshold-1 failures, a success, then one failure — breaker never opened.
        assert provider.impl_calls == len(script)


class TestChatCompletionPipeline:
    """The breaker-open error response survives the full chat_completion stack
    (rate limiter → backoff handler → guarded completion) without being
    retried or misread as a rate limit."""

    async def test_open_breaker_fails_fast_through_chat_completion(self):
        threshold = CircuitBreakerDefaults.LLM_FAILURE_THRESHOLD
        provider = _ScriptedProvider(
            "cbtest-pipeline",
            [_err("cbtest-pipeline")] * threshold + [_ok("cbtest-pipeline")],
        )

        for _ in range(threshold):
            response = await provider.chat_completion(_request())
            assert response.error == "connection refused"

        blocked = await provider.chat_completion(_request())
        assert "circuit breaker open" in blocked.error
        assert provider.impl_calls == threshold  # impl never reached while open
        stats = provider.get_stats()
        assert stats["error_rate"] <= 1.0


class TestNoMethodLevelBreaker:
    """GH#11488: ``_chat_completion_impl`` must not carry a breaker decorator.

    The method returns errors via ``LLMResponse.error`` instead of raising, so
    a method-level ``@circuit_breaker_async`` never records real failures —
    and now it would double-wrap ``BaseProvider._guarded_completion``.
    """

    def test_no_breaker_decorator_on_chat_completion_impl(self):
        providers_dir = Path(__file__).parent / "providers"
        pattern = re.compile(r"@circuit_breaker_async[\s\S]{0,300}?async def _chat_completion_impl")
        offenders = [
            path.name for path in sorted(providers_dir.glob("*.py")) if pattern.search(path.read_text(encoding="utf-8"))
        ]
        assert not offenders, f"method-level breaker on _chat_completion_impl in: {offenders}"


class TestAttemptProgress:
    """#15950 AC4: every attempt reports progress to its claimed run, not only the last.

    The backoff handler waits up to its cap plus jitter between rate-limited
    attempts. Reported once after the whole retry loop, a run waiting out its
    provider could go silent for several waits and be marked stalled while
    doing exactly what it should.
    """

    async def test_a_retried_call_reports_progress_for_each_attempt(self, monkeypatch):
        from . import base_provider
        from .optimization.rate_limiter import RateLimitConfig, RateLimitHandler

        reports: List[str] = []
        monkeypatch.setattr(base_provider, "record_progress", lambda: reports.append("progress"))
        no_wait = RateLimitConfig(max_retries=2, base_delay=0.0, max_delay=0.0, jitter_factor=0.0)
        monkeypatch.setattr(base_provider, "get_backoff_handler", lambda: RateLimitHandler(config=no_wait))
        provider = _ScriptedProvider(
            "cbtest-progress", [_err("cbtest-progress", "429 too many requests"), _ok("cbtest-progress")]
        )

        response = await provider.chat_completion(_request())

        assert response.content == "ok" and provider.impl_calls == 2, "the rate-limited attempt was not retried"
        assert reports == ["progress", "progress"], "an attempt went by without reporting progress"

    async def test_a_breaker_rejected_attempt_still_reports_progress(self, monkeypatch):
        """Failing fast on an open breaker is an attempt that ended, and the run behind it is working."""
        from types import SimpleNamespace

        from . import base_provider

        reports: List[str] = []
        monkeypatch.setattr(base_provider, "record_progress", lambda: reports.append("progress"))
        provider = _ScriptedProvider("cbtest-progress-open", [])
        monkeypatch.setattr(provider, "_completion_circuit_breaker", lambda: SimpleNamespace(is_rejecting=True))

        response = await provider.chat_completion(_request())

        assert "circuit breaker open" in response.error and provider.impl_calls == 0
        assert reports == ["progress"], "a breaker-rejected attempt went by without reporting progress"
