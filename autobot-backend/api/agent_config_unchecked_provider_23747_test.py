# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An agent whose configured provider has no health checker reports ``unknown``, not ``unhealthy`` (#23747)."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import config as config_package
from api import agent_config

_AGENT = next(iter(agent_config.DEFAULT_AGENT_CONFIGS))


async def _health(available: bool | None) -> dict:
    manager = MagicMock()
    manager.get_nested.side_effect = lambda _key, default=None: default
    with (
        patch.object(config_package, "config_manager", manager),
        patch.object(agent_config, "_check_provider_availability", AsyncMock(return_value=(available, 0.0))),
    ):
        response = await agent_config.check_agent_health(_AGENT, admin_check=True)
    return json.loads(response.body)


@pytest.mark.asyncio
async def test_a_provider_without_a_checker_is_not_checked() -> None:
    with patch.dict(agent_config.DEFAULT_AGENT_CONFIGS[_AGENT], {"provider": "bedrock"}):
        assert await agent_config._check_provider_availability(_AGENT) == (None, 0.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("available", "status"), [(None, "unknown"), (True, "healthy"), (False, "unhealthy")])
async def test_status_follows_the_check(available: bool | None, status: str) -> None:
    body = await _health(available)
    assert (body["status"], body["checks"]["provider_available"]) == (status, available)
