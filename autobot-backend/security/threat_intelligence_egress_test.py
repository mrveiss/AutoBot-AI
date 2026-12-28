# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every threat-intel outbound call is egress-guarded and releases its manager slot (#23047)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from security.threat_intelligence import URLVoidClient, VirusTotalClient


@pytest.mark.asyncio
async def test_every_virustotal_and_urlvoid_call_is_egress_guarded_and_slot_tracked():
    """#23047: the URL check, the submit and the APIVoid lookup (a v2 POST) all pass the egress policy via tracked_request."""
    from autobot_shared.http_egress_guard import EGRESS_POLICY

    response = AsyncMock(status=404)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    vt = VirusTotalClient(api_key="k")  # pragma: allowlist secret
    vt._http_client = MagicMock(tracked_request=MagicMock(return_value=response))
    with (
        patch("security.threat_intelligence.acquire_provider_slot", AsyncMock(return_value=None)),
        patch("security.threat_intelligence.refund_unbilled", AsyncMock()),
    ):
        await vt.check_url("https://example.com")  # 404 -> submits for analysis: GET, then POST
        uv = URLVoidClient(api_key="k")  # pragma: allowlist secret
        uv._http_client = MagicMock(tracked_request=MagicMock(return_value=response))
        await uv.check_domain("https://example.com")
    calls = vt._http_client.tracked_request.call_args_list + uv._http_client.tracked_request.call_args_list
    assert [c.args[0] for c in calls] == ["GET", "POST", "POST"]
    assert all(c.kwargs["guard_egress"] is EGRESS_POLICY for c in calls)
