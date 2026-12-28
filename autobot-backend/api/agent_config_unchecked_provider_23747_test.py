# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Agent health checks the provider set for that agent, and reports ``unknown`` when it has no checker (#23747)."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import config as config_package
from api import agent_config
from services.provider_health import ProviderHealthManager

_AGENT = next(iter(agent_config.DEFAULT_AGENT_CONFIGS))


async def _health(available: bool | None, saved: dict | None = None) -> tuple[dict, str]:
    """The response body, and the provider that was checked; *saved* holds the settings stored for the agent."""
    manager = MagicMock()
    manager.get_nested.side_effect = lambda key, default=None: (saved or {}).get(key, default)
    check = AsyncMock(return_value=(available, 0.0))
    with (
        patch.object(config_package, "config_manager", manager),
        patch.object(agent_config, "_get_agent_config_from_slm", AsyncMock(return_value=None)),
        patch.object(agent_config, "_check_provider_availability", check),
    ):
        response = await agent_config.check_agent_health(_AGENT, admin_check=True)
    return json.loads(response.body), check.await_args.args[1]


@pytest.mark.asyncio
async def test_a_provider_without_a_checker_is_not_checked() -> None:
    with patch.object(ProviderHealthManager, "_providers", {"ollama": MagicMock()}):
        assert await agent_config._check_provider_availability(_AGENT, "bedrock") == (None, 0.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("available", "status"), [(None, "unknown"), (True, "healthy"), (False, "unhealthy")])
async def test_status_follows_the_check(available: bool | None, status: str) -> None:
    body, _checked = await _health(available)
    assert (body["status"], body["checks"]["provider_available"]) == (status, available)


@pytest.mark.asyncio
async def test_the_provider_set_for_the_agent_is_the_one_checked() -> None:
    _body, checked = await _health(True, {f"agents.{_AGENT}.provider": "openai"})
    assert checked == "openai"
