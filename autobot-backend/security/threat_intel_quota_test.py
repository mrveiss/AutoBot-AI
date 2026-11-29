# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Quota, rate-limit-default and key-resolution behaviour of the threat-intel clients (#22614).

Covers: non-zero provider rate-limit defaults, a zero limit refused instead of waited on,
VirusTotal daily and monthly quota exhaustion (no outbound call, surfaced on the status
result), and a vault key applying without a restart.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.ssot_config import MiscConfig
from security import threat_intel_quota as quota
from security.threat_intelligence import ThreatIntelligenceService, URLVoidClient, VirusTotalClient

_REDIS = "security.threat_intel_quota.get_async_redis_client"
_LIMITS = {quota.VIRUSTOTAL: {"day": 2, "month": 3}}


class FakeCounterRedis:
    """Minimal counter store: incr / decr / expire / get."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def decr(self, key):
        self.counts[key] -= 1
        return self.counts[key]

    async def expire(self, key, seconds):
        return True

    async def get(self, key):
        return self.counts.get(key)


@pytest.fixture
def redis():
    fake = FakeCounterRedis()
    with patch(_REDIS, new=AsyncMock(return_value=fake)), patch.dict(quota._QUOTAS, _LIMITS, clear=True):
        yield fake


class TestRateLimitDefaults:
    def test_free_tier_defaults_are_non_zero(self):
        assert MiscConfig.model_fields["virustotal_rate_limit"].default == 4
        assert MiscConfig.model_fields["urlvoid_rate_limit"].default == 10

    def test_quota_constants_default_to_the_public_api_limits(self):
        assert quota.VIRUSTOTAL_DAILY_QUOTA == 500
        assert quota.VIRUSTOTAL_MONTHLY_QUOTA == 15500

    @pytest.mark.asyncio
    @pytest.mark.parametrize("client_cls", [VirusTotalClient, URLVoidClient])
    async def test_zero_limit_is_an_error_result_not_a_wait(self, client_cls):
        client = client_cls(api_key="k", rate_limit=0)
        client._http_client = MagicMock()
        result = (
            await client.check_url("https://x.test")
            if client_cls is VirusTotalClient
            else (await client.check_domain("https://x.test"))
        )
        assert result["success"] is False
        assert result["limit_reason"] == "rate_limit_misconfigured"
        client._http_client.get.assert_not_called()


class TestQuotaExhaustion:
    @pytest.mark.asyncio
    async def test_daily_quota_exhausted_refunds_and_reports(self, redis):
        assert await quota.consume_quota(quota.VIRUSTOTAL) is None
        assert await quota.consume_quota(quota.VIRUSTOTAL) is None
        assert await quota.consume_quota(quota.VIRUSTOTAL) == "day"
        assert redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] == 2

    @pytest.mark.asyncio
    async def test_monthly_quota_exhausted(self, redis):
        redis.counts[quota._counter_key(quota.VIRUSTOTAL, "month")] = 3
        assert await quota.consume_quota(quota.VIRUSTOTAL) == "month"
        assert redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] == 0

    @pytest.mark.asyncio
    async def test_exhausted_quota_makes_no_outbound_call(self, redis):
        redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] = 2
        client = VirusTotalClient(api_key="k", rate_limit=4)
        client._rate_limiter.acquire_window = AsyncMock(return_value=True)
        client._http_client = MagicMock()
        result = await client.check_url("https://x.test")
        assert result["success"] is False
        assert result["limit_reason"] == "quota_exhausted"
        assert "daily quota exhausted" in result["error"]
        client._http_client.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_status_surfaces_exhaustion_and_limits(self, redis):
        redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] = 2
        service = ThreatIntelligenceService(virustotal_api_key="k", urlvoid_api_key="")
        for c in service.clients.values():
            c._rate_limiter.get_remaining_in_window = AsyncMock(return_value=1)
        status = await service.get_service_status()
        assert status["virustotal"]["quota"]["exhausted"] is True
        assert status["virustotal"]["quota"]["day"] == {"limit": 2, "used": 2, "exhausted": True}
        assert status["virustotal"]["requests_per_minute"] == service.clients["virustotal"]._rate_limit
        assert status["urlvoid"]["quota"] is None

    @pytest.mark.asyncio
    async def test_unreadable_counter_is_reported_not_zero(self):
        with patch(_REDIS, new=AsyncMock(return_value=None)), patch.dict(quota._QUOTAS, _LIMITS, clear=True):
            status = await quota.quota_status(quota.VIRUSTOTAL)
        assert status["day"]["used"] is None
        assert status["exhausted"] is False


class TestKeyResolvesWithoutRestart:
    def test_key_saved_after_construction_is_used(self):
        with patch("security.threat_intel_quota.resolve_provider_key", return_value=""):
            client = VirusTotalClient()
            assert client.is_configured is False
        with patch("security.threat_intel_quota.resolve_provider_key", return_value="vault-key"):
            assert client.is_configured is True
            assert client._api_key == "vault-key"  # pragma: allowlist secret

    def test_explicit_key_wins(self):
        with patch("security.threat_intel_quota.resolve_provider_key", return_value="vault-key"):
            assert URLVoidClient(api_key="given")._api_key == "given"  # pragma: allowlist secret
