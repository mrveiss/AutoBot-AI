# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""VirusTotal domain-report lookup for the shared threat-intel client (#22614).

Domain reputation reads the DOMAIN object (``/domains/{domain}``), whose detections VirusTotal records against
the domain itself. A URL lookup of ``http://{domain}`` reads a different object, so it can miss them, and a
URL with no report is only submitted for analysis, which carries no verdict. A domain with no report is
therefore an unavailable result here, never a clean one. The key, rate limit and quota are the client's own.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Dict
from urllib.parse import quote

import aiohttp

from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from security.threat_intel_quota import VIRUSTOTAL, acquire_provider_slot

if TYPE_CHECKING:
    from security.threat_intelligence import VirusTotalClient

logger = get_logger(__name__)


async def _read_report(client: "VirusTotalClient", domain: str, api_key: str) -> Dict[str, Any]:
    endpoint = f"{client.BASE_URL}/domains/{quote(domain, safe='')}"
    headers = {"x-apikey": api_key, "Accept": "application/json"}
    timeout = aiohttp.ClientTimeout(total=client._timeout)
    async with client._http_client.tracked_request(
        "GET", endpoint, headers=headers, timeout=timeout, guard_egress=EGRESS_POLICY
    ) as response:  # releases the manager's active-request slot, parse failure included (#22641)
        if response.status == 200:
            return _verdict(client, await response.json())
        if response.status == 404:
            return client._build_error_response("VirusTotal has no report for this domain yet")
        if response.status == 429:
            return client._build_error_response("VirusTotal rate limit exceeded")
        return client._build_error_response(f"VirusTotal API error: HTTP {response.status}")


def _verdict(client: "VirusTotalClient", report: Dict[str, Any]) -> Dict[str, Any]:
    """The parsed report, or an unavailable result when it holds no analysis (never a clean verdict, #22641)."""
    stats = ((report.get("data") or {}).get("attributes") or {}).get("last_analysis_stats")
    if not stats or not sum(stats.values()):
        return client._build_error_response("VirusTotal has no analysis for this domain yet")
    return client._parse_url_response(report)


async def check_virustotal_domain(client: "VirusTotalClient", domain: str) -> Dict[str, Any]:
    """Domain-report verdict (same shape as ``check_url``); ``success: False`` whenever there is no verdict."""
    if not (api_key := client._api_key):  # read once per request, vault-first
        return client._build_error_response("VirusTotal API key not configured")
    try:
        if blocked := await acquire_provider_slot(client._rate_limiter, client._rl_key, VIRUSTOTAL, client._rate_limit):
            return blocked
        return await _read_report(client, domain, api_key)
    except asyncio.TimeoutError:
        logger.warning("VirusTotal API timeout for domain: %s", domain)
        return client._build_error_response("Request timeout")
    except Exception as exc:  # noqa: BLE001 -- a failed lookup is an unavailable result, never a verdict
        logger.error("VirusTotal domain lookup error: %s", type(exc).__name__)
        return client._build_error_response("Threat intelligence request failed")
