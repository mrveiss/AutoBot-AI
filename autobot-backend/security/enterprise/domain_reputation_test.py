# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""DomainReputationService reads provider keys through the shared threat-intel clients (#22614)."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from security.enterprise.domain_reputation import DomainReputationService

_YAML = Path(__file__).resolve().parents[3] / "autobot-infrastructure/shared/config/security/domain_security.yaml"


def _service_with(client: MagicMock) -> MagicMock:
    service = MagicMock()
    service.clients = {"virustotal": client, "urlvoid": client}
    return service


@pytest.fixture
def reputation():
    with patch.object(DomainReputationService, "__init__", lambda self, *a, **k: None):
        svc = DomainReputationService()
        svc.config = {"domain_security": {"reputation_services": {"virustotal": {"enabled": True}}}}
        yield svc


class TestSingleKeySource:
    def test_yaml_holds_no_api_key_fields(self):
        services = yaml.safe_load(_YAML.read_text(encoding="utf-8"))["domain_security"]["reputation_services"]
        assert services and all("api_key" not in cfg for cfg in services.values())

    def test_enabled_flag_alone_gates_the_service(self, reputation):
        assert reputation._is_service_enabled("virustotal") is True
        assert reputation._is_service_enabled("urlvoid") is False

    @pytest.mark.asyncio
    async def test_unconfigured_client_yields_no_result(self, reputation):
        client = MagicMock(is_configured=False)
        with patch(
            "security.enterprise.domain_reputation.get_threat_intelligence_service",
            AsyncMock(return_value=_service_with(client)),
        ):
            assert await reputation._check_virustotal("example.com") is None

    @pytest.mark.asyncio
    async def test_virustotal_result_comes_from_the_domain_report_with_its_detections(self, reputation):
        client = MagicMock(is_configured=True)
        domain_report = AsyncMock(return_value={"success": True, "score": 0.4, "malicious_count": 3})
        with (
            patch(
                "security.enterprise.domain_reputation.get_threat_intelligence_service",
                AsyncMock(return_value=_service_with(client)),
            ),
            patch("security.enterprise.domain_reputation.check_virustotal_domain", domain_report),
        ):
            result = await reputation._check_virustotal("example.com")
        domain_report.assert_awaited_once_with(client, "example.com")
        client.check_url.assert_not_called()  # a URL lookup reads a different object and can miss domain detections
        assert result["service"] == "virustotal"
        assert result["malicious"] is True
        assert result["reputation_score"] == 0.4

    @pytest.mark.asyncio
    async def test_urlvoid_result_comes_from_the_shared_client(self, reputation):
        client = MagicMock(is_configured=True)
        client.check_domain = AsyncMock(return_value={"success": True, "score": 1.0})
        with patch(
            "security.enterprise.domain_reputation.get_threat_intelligence_service",
            AsyncMock(return_value=_service_with(client)),
        ):
            result = await reputation._check_urlvoid("example.com")
        client.check_domain.assert_awaited_once_with("http://example.com")
        assert result["service"] == "urlvoid" and result["malicious"] is False

    @pytest.mark.asyncio
    async def test_a_pending_analysis_is_unavailable_not_clean(self, reputation):
        client = MagicMock(is_configured=True)
        pending = {"success": True, "score": 0.5, "status": "submitted_for_analysis"}
        with (
            patch(
                "security.enterprise.domain_reputation.get_threat_intelligence_service",
                AsyncMock(return_value=_service_with(client)),
            ),
            patch("security.enterprise.domain_reputation.check_virustotal_domain", AsyncMock(return_value=pending)),
        ):
            assert await reputation._check_virustotal("example.com") is None

    @pytest.mark.asyncio
    async def test_quota_exhausted_client_result_is_dropped_with_a_warning(self, reputation):
        client = MagicMock(is_configured=True)
        exhausted = {"success": False, "error": "virustotal daily quota exhausted"}
        with (
            patch(
                "security.enterprise.domain_reputation.get_threat_intelligence_service",
                AsyncMock(return_value=_service_with(client)),
            ),
            patch("security.enterprise.domain_reputation.check_virustotal_domain", AsyncMock(return_value=exhausted)),
        ):
            assert await reputation._check_virustotal("example.com") is None
