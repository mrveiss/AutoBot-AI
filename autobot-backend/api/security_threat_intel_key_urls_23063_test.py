# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The threat-intel status response carries each provider's key page (#23063)."""

from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlparse

import pytest

import api.security as security_api
from constants.threat_intel_constants import KEY_URLS, URLVOID, VIRUSTOTAL, VIRUSTOTAL_API_URL
from security.threat_intelligence import VirusTotalClient


def test_the_virustotal_client_uses_the_provider_module_api_url():
    assert VirusTotalClient.BASE_URL is VIRUSTOTAL_API_URL


def test_key_urls_name_the_current_providers():
    assert set(KEY_URLS) == {VIRUSTOTAL, URLVOID}
    assert urlparse(KEY_URLS[URLVOID]).hostname == "www.apivoid.com"  # the current provider, never the legacy host


def test_response_model_declares_key_urls():
    assert "key_urls" in security_api.ThreatIntelStatusWithKeyUrls.model_fields


@pytest.mark.asyncio
async def test_status_endpoint_returns_key_urls():
    service = MagicMock(is_any_service_configured=False)
    service.get_service_status = AsyncMock(return_value={"virustotal": {}, "urlvoid": {}, "cache": {}})
    with patch.object(security_api, "get_threat_intelligence_service", AsyncMock(return_value=service)):
        result = await security_api.get_threat_intel_status(MagicMock())
    assert result.key_urls == KEY_URLS
