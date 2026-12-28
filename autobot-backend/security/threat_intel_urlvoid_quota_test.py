# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""URLVoid quotas: the plan sets the monthly credits, a daily cap only when configured (#22614, AC5)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.env_registry import REGISTRY
from autobot_shared.network_constants import NetworkConstants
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


def _client_answering(status: int, body: object = None, error: Exception | None = None) -> URLVoidClient:
    """A client whose one HTTP call returns *status* and *body*, or raises *error*; the minute window always grants."""
    response = AsyncMock(status=status)
    response.json = AsyncMock(return_value=body)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    client = URLVoidClient(api_key="k", rate_limit=10)  # pragma: allowlist secret
    client._rate_limiter.acquire_window = AsyncMock(return_value=True)
    client._http_client = MagicMock(tracked_request=MagicMock(return_value=response, side_effect=error))
    return client


def _month_used(redis) -> int:
    return redis.counts[quota._counter_key(quota.URLVOID, "month")]


@pytest.mark.asyncio
async def test_an_http_200_spends_one_credit_and_keeps_it(redis):
    body = {"blacklists": {"engines": [], "detections": 0, "engines_count": 30}}
    result = await _client_answering(200, body).check_domain("https://x.test")
    assert result["success"] is True and _month_used(redis) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 429, 500])
async def test_a_response_that_is_not_http_200_is_not_billed_so_its_credit_is_returned(redis, status):
    result = await _client_answering(status).check_domain("https://x.test")
    assert result["success"] is False
    assert _month_used(redis) == 0
    assert redis.counts[quota._counter_key(quota.URLVOID, "day")] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimeoutError(), ConnectionError("down")])
async def test_a_call_that_never_got_a_response_is_not_billed_so_its_credit_is_returned(redis, error):
    result = await _client_answering(200, error=error).check_domain("https://x.test")
    assert result["success"] is False
    assert _month_used(redis) == 0


@pytest.mark.asyncio
async def test_an_unreadable_http_200_body_is_billed_so_its_credit_stays_spent(redis):
    client = _client_answering(200)
    client._http_client.tracked_request.return_value.json = AsyncMock(side_effect=ValueError("not json"))
    assert (await client.check_domain("https://x.test"))["success"] is False
    assert _month_used(redis) == 1


@pytest.mark.asyncio
async def test_a_cancelled_call_that_never_got_a_response_returns_its_credit_and_re_raises(redis):
    client = _client_answering(200, error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await client.check_domain("https://x.test")
    assert _month_used(redis) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ConnectionError("reset"), asyncio.CancelledError()])
async def test_a_failure_after_an_http_200_keeps_the_billed_credit(redis, error):
    client = _client_answering(200)
    client._http_client.tracked_request.return_value.json = AsyncMock(side_effect=error)
    try:
        await client.check_domain("https://x.test")
    except asyncio.CancelledError:
        pass
    assert _month_used(redis) == 1


@pytest.mark.asyncio
async def test_the_lookup_is_a_v2_post_with_the_key_in_a_header_and_never_in_the_url(redis):
    client = _client_answering(500)
    await client.check_domain("https://Sub.X.test/path")
    (method, url), kwargs = client._http_client.tracked_request.call_args
    assert (method, url) == ("POST", "https://api.apivoid.com/v2/domain-reputation")
    assert url == NetworkConstants.APIVOID_DOMAIN_REPUTATION_URL  # the SSOT constant, not a literal in the client
    assert kwargs["json"] == {"host": "sub.x.test"}
    assert kwargs["headers"] == {"X-API-Key": "k"} and "k" not in url.rsplit("/", 1)[-1]
