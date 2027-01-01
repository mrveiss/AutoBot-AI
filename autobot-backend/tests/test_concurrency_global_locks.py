# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Concurrency guard tests for async global mutations (Issue #10786).

``api.monitoring._fetch_alertmanager_alerts`` holds ``_alertmanager_cache_lock`` over the
staleness check and the write, so concurrent callers of a stale cache make one HTTP request.
The HTTP client is the stand-in.

The ``database_mcp`` / ``http_client_mcp`` rate-limit counters this file used
to replicate no longer exist: they were folded into the canonical
``autobot_shared.rate_limiter.RateLimiter`` (#18087), and their concurrency
behaviour is pinned against the real implementation in
``autobot_shared/rate_limiter_window_18087_test.py``.
"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import monitoring


@pytest.mark.asyncio
async def test_alertmanager_cache_no_duplicate_fetches(monkeypatch) -> None:
    """Ten callers race on a stale cache: one fetches, the rest and the next batch read the cache."""

    @asynccontextmanager
    async def _request(*_args, **_kwargs):
        await asyncio.sleep(0)  # the round trip yields: the race point
        yield SimpleNamespace(status=200, json=AsyncMock(return_value=[{"labels": {"alertname": "test"}}]))

    client = MagicMock(tracked_request=MagicMock(side_effect=_request))
    monkeypatch.setattr(monitoring, "get_http_client", lambda: client)
    monkeypatch.setattr(monitoring, "_alertmanager_cache", {"alerts": [], "timestamp": 0, "ttl": 10})
    # A fresh lock of the product's own type: the module's one stays bound to the first loop that waited on it.
    monkeypatch.setattr(monitoring, "_alertmanager_cache_lock", type(monitoring._alertmanager_cache_lock)())

    first = await asyncio.gather(*[monitoring._fetch_alertmanager_alerts() for _ in range(10)])
    second = await asyncio.gather(*[monitoring._fetch_alertmanager_alerts() for _ in range(5)])

    assert client.tracked_request.call_count == 1
    assert len(first[0]) == 1
    assert all(alerts == first[0] for alerts in [*first, *second])
