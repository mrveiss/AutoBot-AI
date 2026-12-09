# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The VirusTotal domain-report lookup reads the domain object and never reports a missing report as clean (#22614)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from security.threat_intelligence import VirusTotalClient
from security.virustotal_domain import check_virustotal_domain


def _client(status: int, body: dict | None = None) -> VirusTotalClient:
    client = VirusTotalClient(api_key="k", rate_limit=4)  # pragma: allowlist secret
    response = MagicMock(status=status, json=AsyncMock(return_value=body or {}))
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    client._http_client = MagicMock(get=AsyncMock(return_value=response))
    return client


@pytest.fixture(autouse=True)
def _slot_granted():
    with patch("security.virustotal_domain.acquire_provider_slot", AsyncMock(return_value=None)):
        yield


@pytest.mark.asyncio
async def test_a_domain_report_with_detections_is_malicious():
    body = {"data": {"attributes": {"last_analysis_stats": {"malicious": 3, "harmless": 57}}}}
    client = _client(200, body)
    result = await check_virustotal_domain(client, "example.com")
    assert result["success"] is True and result["malicious_count"] == 3
    assert client._http_client.get.await_args.args[0].endswith("/domains/example.com")


@pytest.mark.asyncio
async def test_a_domain_with_no_report_is_unavailable_not_clean():
    result = await check_virustotal_domain(_client(404), "example.com")
    assert result["success"] is False and result["score"] is None


@pytest.mark.asyncio
async def test_the_domain_is_never_able_to_extend_the_path():
    client = _client(404)
    await check_virustotal_domain(client, "a.test/../urls")
    assert "/domains/a.test%2F..%2Furls" in client._http_client.get.await_args.args[0]
