# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The pricing probe names the kind of failure and keeps its text for the log (#17601)."""

from api.pricing_health import _pricing_health_probe


async def test_a_failing_store_reports_the_kind_of_error_only(monkeypatch):
    def _refuse():
        raise ConnectionError("text meant for the log")

    monkeypatch.setattr("llm_shared.pricing.redis_store.PricingRedisStore", _refuse)

    result = await _pricing_health_probe(None)

    assert result.status == "down"
    assert result.detail == "probe error: ConnectionError"
