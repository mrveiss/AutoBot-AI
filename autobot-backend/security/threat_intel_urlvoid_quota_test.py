# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""URLVoid has per-day and per-month request limits like VirusTotal, with non-zero declared defaults (#22614, AC5)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.env_registry import REGISTRY
from security import threat_intel_quota as quota
from security.threat_intel_quota_test import FakeCounterRedis
from security.threat_intelligence import URLVoidClient

_REDIS = "security.threat_intel_quota.get_async_redis_client"
_LIMITS = {quota.URLVOID: {"day": 2, "month": 3}}


def test_the_declared_defaults_are_non_zero_and_registered_once():
    for env in ("AUTOBOT_URLVOID_DAILY_QUOTA", "AUTOBOT_URLVOID_MONTHLY_QUOTA"):
        assert REGISTRY[env].default >= 1
    assert quota._QUOTAS[quota.URLVOID] == {"day": quota.URLVOID_DAILY_QUOTA, "month": quota.URLVOID_MONTHLY_QUOTA}
    assert quota.URLVOID_DAILY_QUOTA >= 1 and quota.URLVOID_MONTHLY_QUOTA >= 1


@pytest.fixture
def redis():
    fake = FakeCounterRedis()
    with patch(_REDIS, new=AsyncMock(return_value=fake)), patch.dict(quota._QUOTAS, _LIMITS, clear=True):
        yield fake


@pytest.mark.asyncio
async def test_urlvoid_daily_quota_exhausted_is_a_clear_result_and_makes_no_call(redis):
    redis.counts[quota._counter_key(quota.URLVOID, "day")] = 2
    client = URLVoidClient(api_key="k", rate_limit=10)  # pragma: allowlist secret
    client._rate_limiter.acquire_window = AsyncMock(return_value=True)
    client._http_client = MagicMock()

    result = await client.check_domain("https://x.test")

    assert result["success"] is False and result["limit_reason"] == "quota_exhausted"
    assert "daily quota exhausted" in result["error"]
    client._http_client.tracked_request.assert_not_called()
    client._rate_limiter.acquire_window.assert_not_called()


@pytest.mark.asyncio
async def test_urlvoid_monthly_quota_exhausted_refunds_the_day(redis):
    redis.counts[quota._counter_key(quota.URLVOID, "month")] = 3
    assert await quota.consume_quota(quota.URLVOID) == "month"
    assert redis.counts[quota._counter_key(quota.URLVOID, "day")] == 0


@pytest.mark.asyncio
async def test_the_status_reports_the_urlvoid_quota(redis):
    status = await quota.quota_status(quota.URLVOID)
    assert status["day"] == {"limit": 2, "used": 0, "exhausted": False}
