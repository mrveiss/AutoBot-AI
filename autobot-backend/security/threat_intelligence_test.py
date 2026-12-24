# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for Threat Intelligence module.

Tests cover:
- VirusTotal API client with mocked responses
- URLVoid API client with mocked responses
- Rate limiting functionality
- Caching mechanism
- ThreatIntelligenceService aggregation
- Graceful degradation when APIs unavailable
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.monotonic_clock import FakeClock
from autobot_shared.ssot_config import get_config
from autobot_shared.ssot_constants import TTL_1_HOUR
from security.threat_intelligence import (
    ThreatIntelligenceCache,
    ThreatIntelligenceService,
    ThreatLevel,
    ThreatScore,
    URLVoidClient,
    VirusTotalClient,
)


class TestThreatScore:
    """Tests for ThreatScore dataclass"""

    def test_default_values(self):
        """Test default ThreatScore initialization."""
        score = ThreatScore()
        assert score.virustotal_score is None
        assert score.urlvoid_score is None
        assert score.overall_score == 0.5
        assert score.threat_level == ThreatLevel.UNKNOWN
        assert score.sources_checked == 0
        assert score.cached is False

    def test_custom_values(self):
        """Test ThreatScore with custom values."""
        score = ThreatScore(
            virustotal_score=0.9,
            urlvoid_score=0.85,
            overall_score=0.85,
            threat_level=ThreatLevel.LOW,
            sources_checked=2,
        )
        assert score.virustotal_score == 0.9
        assert score.urlvoid_score == 0.85
        assert score.overall_score == 0.85
        assert score.threat_level == ThreatLevel.LOW
        assert score.sources_checked == 2


class TestThreatLevel:
    """Tests for ThreatLevel enum"""

    def test_threat_levels(self):
        """Test all threat level values."""
        assert ThreatLevel.SAFE.value == "safe"
        assert ThreatLevel.LOW.value == "low"
        assert ThreatLevel.MEDIUM.value == "medium"
        assert ThreatLevel.HIGH.value == "high"
        assert ThreatLevel.CRITICAL.value == "critical"
        assert ThreatLevel.UNKNOWN.value == "unknown"


class TestRateLimiterWiring:
    """VirusTotalClient/URLVoidClient delegate to the shared
    autobot_shared.rate_limiter.RateLimiter's custom single-window mode --
    migrated off the retired local RateLimiter class (#12646). The window
    limit algorithm itself is covered by autobot_shared/rate_limiter_test.py;
    these tests pin the wiring (correct max_requests/window_seconds per
    client, independent per-instance keys)."""

    def test_virustotal_wires_configured_rate_limit(self):
        client = VirusTotalClient(api_key="k", rate_limit=7)
        assert client._rate_limit == 7
        assert client._rl_key.startswith("virustotal:")

    def test_urlvoid_wires_configured_rate_limit(self):
        client = URLVoidClient(api_key="k", rate_limit=12)
        assert client._rate_limit == 12
        assert client._rl_key.startswith("urlvoid:")

    def test_distinct_instances_get_distinct_keys(self):
        """Two clients must not share a rate-limit bucket (Issue #12646)."""
        client_a = VirusTotalClient(api_key="k")
        client_b = VirusTotalClient(api_key="k")
        assert client_a._rl_key != client_b._rl_key

    @pytest.mark.asyncio
    async def test_check_url_acquires_with_configured_limit(self):
        """check_url must call acquire_window with this client's rate_limit
        and the fixed 60s window before hitting the API."""
        client = VirusTotalClient(api_key="k", rate_limit=9)
        client._rate_limiter.acquire_window = AsyncMock(return_value=True)

        mock_http_response = AsyncMock()
        mock_http_response.status = 200
        mock_http_response.json = AsyncMock(
            return_value={"data": {"attributes": {"last_analysis_stats": {}, "last_analysis_date": 0}}}
        )
        mock_http_response.__aenter__ = AsyncMock(return_value=mock_http_response)
        mock_http_response.__aexit__ = AsyncMock()
        mock_http_client = MagicMock()
        mock_http_client.tracked_request = MagicMock(return_value=mock_http_response)

        with patch.object(client, "_http_client", mock_http_client):
            await client.check_url("https://example.com")

        client._rate_limiter.acquire_window.assert_called_once_with(
            client._rl_key, max_requests=9, window_seconds=60, wait=True
        )

    @pytest.mark.asyncio
    async def test_check_domain_acquires_with_configured_limit(self):
        """check_domain must call acquire_window with this client's
        rate_limit and the fixed 60s window before hitting the API."""
        client = URLVoidClient(api_key="k", rate_limit=11)
        client._rate_limiter.acquire_window = AsyncMock(return_value=True)

        mock_http_response = AsyncMock()
        mock_http_response.status = 429
        mock_http_response.__aenter__ = AsyncMock(return_value=mock_http_response)
        mock_http_response.__aexit__ = AsyncMock()
        mock_http_client = MagicMock()
        mock_http_client.tracked_request = MagicMock(return_value=mock_http_response)

        with patch.object(client, "_http_client", mock_http_client):
            await client.check_domain("https://example.com")

        client._rate_limiter.acquire_window.assert_called_once_with(
            client._rl_key, max_requests=11, window_seconds=60, wait=True
        )


class TestThreatIntelligenceCache:
    """Tests for ThreatIntelligenceCache class"""

    @pytest.mark.asyncio
    async def test_cache_set_and_get(self):
        """Test basic cache set and get operations."""
        cache = ThreatIntelligenceCache(default_ttl=3600)

        test_score = ThreatScore(
            overall_score=0.9,
            threat_level=ThreatLevel.SAFE,
        )

        await cache.set("https://example.com", test_score)
        result = await cache.get("https://example.com")

        assert result is not None
        assert result.overall_score == 0.9
        assert result.cached is True  # Should be marked as cached

    @pytest.mark.asyncio
    async def test_cache_miss(self):
        """Test cache miss for non-existent URL."""
        cache = ThreatIntelligenceCache()

        result = await cache.get("https://nonexistent.com")
        assert result is None

    @pytest.mark.asyncio
    async def test_cache_expiration(self):
        """Test cache entry expiration."""
        clock = FakeClock()
        cache = ThreatIntelligenceCache(default_ttl=1, clock=clock)  # 1 second TTL

        test_score = ThreatScore(overall_score=0.9)
        await cache.set("https://example.com", test_score)

        # Should be in cache
        result = await cache.get("https://example.com")
        assert result is not None

        clock.advance(1.1)

        # Should be expired
        result = await cache.get("https://example.com")
        assert result is None

    @pytest.mark.asyncio
    async def test_backward_wall_clock_step_does_not_extend_ttl(self):
        """A backward time.time() step must not keep an entry alive (#18888)."""
        clock = FakeClock()
        cache = ThreatIntelligenceCache(default_ttl=1, clock=clock)
        await cache.set("https://example.com", ThreatScore())
        clock.advance(1.1)
        with patch("time.time", return_value=0.0):
            assert await cache.get("https://example.com") is None

    @pytest.mark.asyncio
    async def test_clear_expired(self):
        """Test clearing expired entries."""
        clock = FakeClock()
        cache = ThreatIntelligenceCache(default_ttl=1, clock=clock)

        await cache.set("https://example1.com", ThreatScore())
        await cache.set("https://example2.com", ThreatScore())

        clock.advance(1.1)

        # Add fresh entry
        await cache.set("https://example3.com", ThreatScore(), ttl=TTL_1_HOUR)

        await cache.clear_expired()

        # Only example3.com should remain
        assert await cache.get("https://example1.com") is None
        assert await cache.get("https://example2.com") is None
        assert await cache.get("https://example3.com") is not None


class TestVirusTotalClient:
    """Tests for VirusTotal API client"""

    def test_is_configured_with_key(self):
        """Test is_configured returns True when API key is set."""
        client = VirusTotalClient(api_key="test-api-key")
        assert client.is_configured is True

    def test_is_configured_without_key(self):
        """Test is_configured returns False without API key."""
        with patch.dict("os.environ", {"VIRUSTOTAL_API_KEY": ""}):
            client = VirusTotalClient(api_key="")
            assert client.is_configured is False

    @pytest.mark.asyncio
    async def test_check_url_not_configured(self):
        """Test check_url returns error when not configured."""
        client = VirusTotalClient(api_key="")

        result = await client.check_url("https://example.com")

        assert result["success"] is False
        assert "not configured" in result["error"]
        assert result["score"] is None

    def test_get_url_id(self):
        """Test URL ID generation for VirusTotal."""
        client = VirusTotalClient(api_key="test")
        url_id = client._get_url_id("https://example.com")

        # URL ID should be base64 encoded without padding
        assert isinstance(url_id, str)
        assert "=" not in url_id  # No padding

    @pytest.mark.asyncio
    async def test_check_url_success(self):
        """Test successful URL check with mocked response."""
        client = VirusTotalClient(api_key="test-key")

        mock_response = {
            "data": {
                "attributes": {
                    "last_analysis_stats": {
                        "harmless": 70,
                        "malicious": 0,
                        "suspicious": 2,
                        "undetected": 8,
                    },
                    "last_analysis_date": 1700000000,
                    "categories": {"category1": "technology"},
                }
            }
        }

        mock_http_response = AsyncMock()
        mock_http_response.status = 200
        mock_http_response.json = AsyncMock(return_value=mock_response)
        mock_http_response.__aenter__ = AsyncMock(return_value=mock_http_response)
        mock_http_response.__aexit__ = AsyncMock()

        mock_http_client = MagicMock()
        mock_http_client.tracked_request = MagicMock(return_value=mock_http_response)

        with patch.object(client, "_http_client", mock_http_client):
            result = await client.check_url("https://example.com")

        assert result["success"] is True
        assert result["score"] is not None
        assert 0.0 <= result["score"] <= 1.0
        assert result["malicious_count"] == 0
        assert result["suspicious_count"] == 2

    @pytest.mark.asyncio
    async def test_check_url_rate_limited(self):
        """Test rate limit response handling."""
        client = VirusTotalClient(api_key="test-key")

        mock_http_response = AsyncMock()
        mock_http_response.status = 429
        mock_http_response.__aenter__ = AsyncMock(return_value=mock_http_response)
        mock_http_response.__aexit__ = AsyncMock()

        mock_http_client = MagicMock()
        mock_http_client.tracked_request = MagicMock(return_value=mock_http_response)

        with patch.object(client, "_http_client", mock_http_client):
            result = await client.check_url("https://example.com")

        assert result["success"] is False
        assert "rate limit" in result["error"].lower()


class TestURLVoidClient:
    """Tests for URLVoid API client"""

    def test_is_configured_with_key(self):
        """Test is_configured returns True when API key is set."""
        client = URLVoidClient(api_key="test-api-key")
        assert client.is_configured is True

    def test_is_configured_without_key(self):
        """Test is_configured returns False without API key."""
        with patch.dict("os.environ", {"URLVOID_API_KEY": ""}):
            client = URLVoidClient(api_key="")
            assert client.is_configured is False

    @pytest.mark.asyncio
    async def test_check_domain_not_configured(self):
        """Test check_domain returns error when not configured."""
        client = URLVoidClient(api_key="")

        result = await client.check_domain("https://example.com")

        assert result["success"] is False
        assert "not configured" in result["error"]
        assert result["score"] is None

    @staticmethod
    def _v2_body(detections: int, engines: list[dict]) -> dict:
        """An APIVoid v2 body: ``blacklists.engines`` is an object keyed by string index, one entry per engine."""
        keyed = {str(i): engine for i, engine in enumerate(engines)}
        return {
            "host": "example.com",
            "blacklists": {"engines": keyed, "detections": detections, "engines_count": len(engines)},
        }

    @staticmethod
    def _engine(name: str, detected: bool) -> dict:
        """One v2 engine entry, with every field the documented sample carries."""
        return {
            "name": name,
            "detected": detected,
            "reference": "https://example.test",
            "confidence": "high",
            "elapsed_ms": 12,
        }

    def test_parse_v2_response_success(self):
        """A clean APIVoid v2 body scores 1.0 (#23063)."""
        client = URLVoidClient(api_key="test")
        engines = [self._engine(f"E{i}", False) for i in range(40)]

        result = client._parse_response(self._v2_body(0, engines), "example.com")

        assert result["success"] is True
        assert result["score"] == 1.0  # No detections
        assert result["detections"] == 0
        assert result["engines_count"] == 40

    def test_parse_v2_response_with_detections(self):
        """Detections lower the score and the detecting engines are listed by name."""
        client = URLVoidClient(api_key="test")
        engines = [self._engine(f"E{i}", False) for i in range(38)]
        engines += [self._engine("SpamHaus", True), self._engine("MalwarePatrol", True)]
        body = self._v2_body(5, engines)

        result = client._parse_response(body, "malicious.com")

        assert result["success"] is True
        assert result["score"] == 0.875  # (40-5)/40
        assert result["detections"] == 5
        assert result["blacklists"] == ["SpamHaus", "MalwarePatrol"]

    def test_parse_the_documented_two_engine_sample_names_only_the_detecting_engine(self):
        """The v2 sample: two engines keyed "0"/"1", one detected; the name comes from ``name``, not ``engine``."""
        engines = {"0": self._engine("0Spam", False), "1": self._engine("Spamhaus", True)}
        body = {"blacklists": {"engines": engines, "detections": 1, "engines_count": 2, "detection_rate": "50%"}}

        result = URLVoidClient(api_key="test")._parse_response(body, "x.test")

        assert result["success"] is True
        assert result["blacklists"] == ["Spamhaus"]
        assert (result["detections"], result["engines_count"], result["score"]) == (1, 2, 0.5)

    @pytest.mark.parametrize(
        "payload",
        [
            "<response><detections>0</detections></response>",  # the retired URLVoid XML shape
            {"host": "example.com"},  # no ``blacklists`` object
            {"blacklists": {"detections": "many", "engines": []}},  # a count that is not a number
            None,
        ],
    )
    def test_parse_rejects_a_body_that_is_not_v2_domain_reputation(self, payload):
        result = URLVoidClient(api_key="test")._parse_response(payload, "example.com")

        assert result["success"] is False
        assert result["score"] is None

    def test_parse_surfaces_a_provider_error_body(self):
        result = URLVoidClient(api_key="test")._parse_response({"error": "Invalid API key"}, "example.com")

        assert result == {"success": False, "error": "Invalid API key", "score": None}


class TestThreatIntelligenceService:
    """Tests for ThreatIntelligenceService class"""

    def test_init_default(self):
        """Test default initialization."""
        with patch.dict(
            "os.environ",
            {
                "VIRUSTOTAL_API_KEY": "",
                "URLVOID_API_KEY": "",
            },
        ):
            service = ThreatIntelligenceService()
            assert service.is_any_service_configured is False

    def test_init_with_api_keys(self):
        """Test initialization with API keys."""
        service = ThreatIntelligenceService(
            virustotal_api_key="vt-key",
            urlvoid_api_key="uv-key",
        )
        assert service.is_any_service_configured is True

    def test_an_omitted_rate_limit_is_read_when_the_service_is_built(self, monkeypatch):
        """Not when the module was imported; an explicit limit still wins (#19730)."""
        monkeypatch.setattr(get_config().misc, "virustotal_rate_limit", 2)
        service = ThreatIntelligenceService(urlvoid_rate_limit=7)
        assert (service._virustotal._rate_limit, service._urlvoid._rate_limit) == (2, 7)

    def test_calculate_threat_level(self):
        """Test threat level calculation from score."""
        service = ThreatIntelligenceService()

        assert service._calculate_threat_level(0.95) == ThreatLevel.SAFE
        assert service._calculate_threat_level(0.80) == ThreatLevel.LOW
        assert service._calculate_threat_level(0.60) == ThreatLevel.MEDIUM
        assert service._calculate_threat_level(0.40) == ThreatLevel.HIGH
        assert service._calculate_threat_level(0.20) == ThreatLevel.CRITICAL

    @pytest.mark.asyncio
    async def test_check_url_no_services(self):
        """Test URL check when no services configured."""
        with patch.dict(
            "os.environ",
            {
                "VIRUSTOTAL_API_KEY": "",
                "URLVOID_API_KEY": "",
            },
        ):
            service = ThreatIntelligenceService()
            result = await service.check_url_reputation("https://example.com")

            assert result.overall_score == 0.5  # Neutral
            assert result.sources_checked == 0

    @pytest.mark.asyncio
    async def test_check_url_cached(self):
        """Test URL check returns cached result."""
        service = ThreatIntelligenceService()

        # Pre-populate cache
        cached_score = ThreatScore(
            overall_score=0.9,
            threat_level=ThreatLevel.SAFE,
            sources_checked=2,
        )
        await service._cache.set("https://example.com", cached_score)

        result = await service.check_url_reputation("https://example.com")

        assert result.overall_score == 0.9
        assert result.cached is True

    @pytest.mark.asyncio
    async def test_get_service_status(self):
        """Test getting service status."""
        service = ThreatIntelligenceService(
            virustotal_api_key="vt-key",
            urlvoid_api_key="",
        )

        status = await service.get_service_status()

        assert "virustotal" in status
        assert "urlvoid" in status
        assert status["virustotal"]["configured"] is True
        assert status["urlvoid"]["configured"] is False

    @pytest.mark.asyncio
    async def test_check_url_aggregation(self):
        """Test URL check aggregates results from multiple sources."""
        service = ThreatIntelligenceService(
            virustotal_api_key="vt-key",
            urlvoid_api_key="uv-key",
        )

        # Mock VirusTotal response
        vt_result = {"success": True, "score": 0.9}
        service._virustotal.check_url = AsyncMock(return_value=vt_result)

        # Mock URLVoid response
        uv_result = {"success": True, "score": 0.8}
        service._urlvoid.check_domain = AsyncMock(return_value=uv_result)

        result = await service.check_url_reputation("https://example.com")

        # Should use minimum score (most conservative)
        assert result.overall_score == 0.8
        assert result.virustotal_score == 0.9
        assert result.urlvoid_score == 0.8
        assert result.sources_checked == 2


class TestGracefulDegradation:
    """Tests for graceful degradation behavior"""

    @pytest.mark.asyncio
    async def test_virustotal_timeout_fallback(self):
        """Test handling of VirusTotal timeout."""
        service = ThreatIntelligenceService(
            virustotal_api_key="vt-key",
            urlvoid_api_key="",
        )

        # Mock timeout
        service._virustotal.check_url = AsyncMock(
            return_value={"success": False, "error": "Request timeout", "score": None}
        )

        result = await service.check_url_reputation("https://example.com")

        # Should return neutral score on failure
        assert result.overall_score == 0.5
        assert result.sources_checked == 0

    @pytest.mark.asyncio
    async def test_partial_service_success(self):
        """Test handling when only one service succeeds."""
        service = ThreatIntelligenceService(
            virustotal_api_key="vt-key",
            urlvoid_api_key="uv-key",
        )

        # VT succeeds
        service._virustotal.check_url = AsyncMock(return_value={"success": True, "score": 0.85})

        # URLVoid fails
        service._urlvoid.check_domain = AsyncMock(return_value={"success": False, "error": "API error", "score": None})

        result = await service.check_url_reputation("https://example.com")

        assert result.overall_score == 0.85
        assert result.virustotal_score == 0.85
        assert result.urlvoid_score is None
        assert result.sources_checked == 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


@pytest.mark.parametrize(("raw", "expected"), [("-5", 1), ("0", 1), ("999999999", 7 * 24 * 3600), ("120", 120)])
def test_the_threat_intel_ttl_env_is_clamped_to_a_positive_bounded_value(monkeypatch, raw, expected):
    """A non-positive TTL would expire every verdict at once and re-query the providers (#18888)."""
    import importlib

    import constants.ttl_constants as ttl

    monkeypatch.setenv("AUTOBOT_THREAT_INTEL_CACHE_TTL", raw)
    try:
        assert importlib.reload(ttl).THREAT_INTEL_CACHE_TTL == expected
    finally:
        monkeypatch.undo()  # the caller's original env (set or unset), not a forced default
        importlib.reload(ttl)
