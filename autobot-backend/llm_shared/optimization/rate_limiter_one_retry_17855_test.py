# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Provider retry has one entry point, ``RateLimitHandler.execute_with_retry`` (#17855 row 10)."""

import pytest

from llm_shared.optimization import rate_limiter
from llm_shared.rate_limit_backoff import get_backoff_handler


def test_the_uncalled_decorator_is_gone():
    assert not hasattr(rate_limiter, "with_rate_limit_retry")


@pytest.mark.asyncio
async def test_the_provider_handler_retries_a_rate_limit(monkeypatch):
    handler = get_backoff_handler()
    monkeypatch.setattr(handler, "_calculate_delay", lambda attempt, retry_after=None: 0.0)
    calls = []

    async def call():
        calls.append(1)
        if len(calls) == 1:
            raise rate_limiter.RateLimitError("429")
        return "ok"

    assert await handler.execute_with_retry(call, provider="p17855") == "ok"
    assert len(calls) == 2
