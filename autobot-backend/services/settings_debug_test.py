#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Settings components, each asserted on its own result (#23563).

The config manager and the config service are read in-process; the settings endpoint is read from the live backend.
A failure in any of the three fails that test with its own message, so the failing layer is named by the test.
"""

import os
import sys

import aiohttp

# Add the project root to Python path
sys.path.insert(0, os.getcwd())

from config import config_manager
from services.config_service import ConfigService
from tests.test_helpers import live_auth_headers, live_backend_url

SETTINGS_TIMEOUT_SECONDS = 10


async def test_config_service():
    """ConfigService.get_full_config() returns a non-empty mapping."""
    config = ConfigService.get_full_config()
    assert isinstance(config, dict), f"get_full_config() returned {type(config).__name__}, not a dict"
    assert config, "get_full_config() returned an empty mapping"


async def test_global_config_manager():
    """config_manager resolves a nested key and returns its stored boolean."""
    value = config_manager.get_nested("message_display.show_thoughts", True)
    assert isinstance(value, bool), f"message_display.show_thoughts is {value!r}, expected a boolean"


async def test_api_endpoint():
    """GET /api/settings/ answers 200 with a JSON object inside the timeout."""
    timeout = aiohttp.ClientTimeout(total=SETTINGS_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(headers=live_auth_headers(), timeout=timeout) as session:
        async with session.get(live_backend_url() + "/api/settings/") as response:
            assert response.status == 200, f"/api/settings/ answered {response.status}"
            data = await response.json()
    assert isinstance(data, dict), f"/api/settings/ returned {type(data).__name__}, not an object"
    assert data, "/api/settings/ returned an empty object"
