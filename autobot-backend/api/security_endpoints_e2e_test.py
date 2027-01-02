#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Security endpoints against a live backend, asserted on what they return (#23563).

The module used to boot the whole backend itself (#13284) and print every result, so it could not fail and cost the
startup budget. It now dials the backend the run provides, like the other live tests, and the `integration` marker
that kept it out of the shards goes with the boot.
"""

import sys
from pathlib import Path

import aiohttp
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests.test_helpers import live_auth_headers, live_backend_url

REQUEST_TIMEOUT_SECONDS = 5
# endpoint -> the keys its JSON object must carry
SECURITY_ENDPOINTS = {
    "/api/security/status": ("security_enabled", "command_security_enabled", "docker_sandbox_enabled"),
    "/api/security/command-history": ("count", "command_history"),
    "/api/security/pending-approvals": ("count",),
    "/api/security/audit-log": ("count",),
}


@pytest.mark.parametrize("endpoint", sorted(SECURITY_ENDPOINTS))
async def test_security_endpoints(endpoint):
    """Each security endpoint answers 200 with a JSON object carrying its documented keys."""
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(headers=live_auth_headers(), timeout=timeout) as session:
        async with session.get(live_backend_url() + endpoint) as response:
            assert response.status == 200, f"{endpoint} answered {response.status}: {await response.text()}"
            data = await response.json()
    assert isinstance(data, dict), f"{endpoint} returned {type(data).__name__}, not an object"
    missing = [key for key in SECURITY_ENDPOINTS[endpoint] if key not in data]
    assert not missing, f"{endpoint} is missing {missing}: {sorted(data)}"
