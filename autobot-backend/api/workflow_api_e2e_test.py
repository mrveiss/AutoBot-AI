#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Workflow API endpoints, asserted on what the live backend returns (#23563).

The chat turn and the plans need an LLM provider behind the backend; without one they fail, they do not skip.
"""

import sys
from pathlib import Path

import aiohttp
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests.test_helpers import live_auth_headers, live_backend_url
from tests.test_live_backend_flows import COMMAND_REQUEST, chat_reply, orchestrated_workflow

CONVERSATIONAL_REQUESTS = ["hello", "thank you"]
COMMAND_REQUESTS = [COMMAND_REQUEST, "show the disk usage of this machine"]


async def test_workflow_endpoints():
    """The list endpoint answers 200, and a planned workflow is reported under its own id."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        async with session.get(live_backend_url() + "/api/workflow/workflows") as response:
            assert response.status == 200, f"GET /workflows answered {response.status}"
            assert "active_workflows" in await response.json()

        await orchestrated_workflow(session, "find tools that would require to do network scan")


async def test_chat_integration_with_workflows():
    """A chat message is answered with a non-empty reply."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await chat_reply(session, "find tools for network scanning")


@pytest.mark.parametrize("message", CONVERSATIONAL_REQUESTS)
async def test_conversational_request_is_answered_without_a_workflow(message):
    """Small talk sent to the execute endpoint is answered at once."""
    request = {"user_message": message, "auto_approve": True}
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        async with session.post(live_backend_url() + "/api/workflow/execute", json=request) as response:
            assert response.status == 200, f"{message!r} answered {response.status}: {await response.text()}"
            result = await response.json()
    assert result.get("type") == "lightweight_response", f"{message!r} was not answered at once: {result}"
    assert result.get("result"), f"the answer to {message!r} is empty"


@pytest.mark.parametrize("message", COMMAND_REQUESTS)
async def test_command_request_is_planned(message):
    """A request that needs commands is planned as a workflow with steps."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await orchestrated_workflow(session, message)
