# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``require_public_https_url`` refuses a token URL whose port would crash egress later (#22734)."""

from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.security.ssrf_guard import SSRFError
from knowledge.connectors import oauth_bundle
from knowledge.connectors.oauth_bundle import require_public_https_url


@pytest.fixture
def resolved():
    """The host check itself is not under test: it resolves, so only the port decides the outcome."""
    with patch.object(oauth_bundle, "resolve_safe_ip", AsyncMock(return_value="203.0.113.7")) as resolve:
        yield resolve


@pytest.mark.asyncio
@pytest.mark.parametrize("port", ["abc", "99999", "65536", "-1"])
async def test_an_invalid_or_out_of_range_port_is_refused_at_create_time(resolved, port):
    with pytest.raises(SSRFError, match="invalid port"):
        await require_public_https_url(f"https://idp.example.com:{port}/token")
    resolved.assert_not_awaited()  # refused before any DNS lookup


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://idp.example.com/token", "https://idp.example.com:8443/token"])
async def test_a_url_without_a_port_or_with_a_valid_one_is_accepted(resolved, url):
    await require_public_https_url(url)
    resolved.assert_awaited_once_with("idp.example.com")


def test_the_refused_port_is_the_one_that_crashes_egress():
    """The refusal exists because the egress origin read raises on the same URL, later and unhandled."""
    from urllib.parse import urlparse

    from knowledge.connectors.egress import _origin

    with pytest.raises(ValueError):
        _origin(urlparse("https://idp.example.com:99999/token"))
