# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The threat-intel status response carries each provider's key page (#23063)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import api.security as security_api
from constants.threat_intel_constants import KEY_URLS, URLVOID, VIRUSTOTAL


def test_key_urls_name_the_current_providers():
    assert set(KEY_URLS) == {VIRUSTOTAL, URLVOID}
    assert "apivoid.com" in KEY_URLS[URLVOID]
    assert "urlvoid.com" not in KEY_URLS[URLVOID]


def test_response_model_declares_key_urls():
    assert "key_urls" in security_api.ThreatIntelStatusWithKeyUrls.model_fields


@pytest.mark.asyncio
async def test_status_endpoint_returns_key_urls():
    service = MagicMock(is_any_service_configured=False)
    service.get_service_status = AsyncMock(return_value={"virustotal": {}, "urlvoid": {}, "cache": {}})
    with patch.object(security_api, "get_threat_intelligence_service", AsyncMock(return_value=service)):
        result = await security_api.get_threat_intel_status(MagicMock())
    assert result.key_urls == KEY_URLS
