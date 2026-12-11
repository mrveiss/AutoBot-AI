# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""URLVoid quotas: the plan sets the monthly credits, a daily cap only when configured (#22614, AC5)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.env_registry import REGISTRY
from security import threat_intel_quota as quota
from security.threat_intel_quota_test import FakeCounterRedis
from security.threat_intelligence import URLVoidClient

_REDIS = "security.threat_intel_quota.get_async_redis_client"
_LIMITS = {quota.URLVOID: {"day": 2, "month": 3}}


def test_the_plan_sets_the_monthly_quota_and_no_daily_cap_is_declared():
    assert REGISTRY["AUTOBOT_URLVOID_PLAN"].default == quota.URLVOID_DEFAULT_PLAN
    assert REGISTRY["AUTOBOT_URLVOID_DAILY_QUOTA"].default is None
    assert REGISTRY["AUTOBOT_URLVOID_MONTHLY_QUOTA"].default is None
    assert quota.URLVOID_PLAN_MONTHLY_CREDITS[quota.URLVOID_DEFAULT_PLAN] == 50_000
    assert all(credits >= 1 for credits in quota.URLVOID_PLAN_MONTHLY_CREDITS.values())


@pytest.fixture
def urlvoid_env(monkeypatch):
    for name in ("AUTOBOT_URLVOID_PLAN", "AUTOBOT_URLVOID_DAILY_QUOTA", "AUTOBOT_URLVOID_MONTHLY_QUOTA"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch.setenv


def test_the_default_plan_sets_the_month_and_leaves_the_day_unbounded(urlvoid_env):
    assert quota.urlvoid_periods() == {"month": 50_000}


def test_the_chosen_plan_sets_the_monthly_credits(urlvoid_env):
    urlvoid_env("AUTOBOT_URLVOID_PLAN", "Growth")
    assert quota.urlvoid_periods() == {"month": 1_000_000}


def test_an_unknown_plan_falls_back_to_the_default_plan(urlvoid_env):
    urlvoid_env("AUTOBOT_URLVOID_PLAN", "premium")
    assert quota.urlvoid_periods() == {"month": 50_000}


def test_explicit_overrides_set_a_daily_cap_and_replace_the_plan_month(urlvoid_env):
    urlvoid_env("AUTOBOT_URLVOID_PLAN", "business")
    urlvoid_env("AUTOBOT_URLVOID_DAILY_QUOTA", "40")
    urlvoid_env("AUTOBOT_URLVOID_MONTHLY_QUOTA", "900")
    assert quota.urlvoid_periods() == {"day": 40, "month": 900}


@pytest.mark.asyncio
async def test_an_unbounded_day_never_counts_or_reports_a_daily_period():
    fake = FakeCounterRedis()
    with patch(_REDIS, new=AsyncMock(return_value=fake)), patch.dict(quota._QUOTAS, {quota.URLVOID: {"month": 3}}):
        assert await quota.consume_quota(quota.URLVOID) is None
        status = await quota.quota_status(quota.URLVOID)
    assert "day" not in status and status["month"]["used"] == 1
    assert not any(":day:" in key for key in fake.counts)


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
