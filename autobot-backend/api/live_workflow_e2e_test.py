#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The workflow system against a live backend, asserted on what it returns (#23563).

The chat turn and the plan need an LLM provider behind the backend; without one they fail, they do not skip. The research
agent probe that used to follow the workflow checks dialed the open internet through an in-process agent and printed
its failure; the agent is covered by its own tests, not here.
"""

import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests.test_helpers import live_auth_headers, live_backend_url
from tests.test_live_backend_flows import COMMAND_REQUEST, chat_reply, orchestrated_workflow


async def test_live_workflow_system():
    """The backend answers, lists workflows, and a submitted request is planned and reported."""
    base_url = live_backend_url()
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        async with session.get(f"{base_url}/api/hello") as response:
            assert response.status == 200, f"/api/hello answered {response.status}"
            assert await response.json()

        async with session.get(f"{base_url}/api/workflow/workflows") as response:
            assert response.status == 200, f"/api/workflow/workflows answered {response.status}"
            assert "active_workflows" in await response.json()

        await orchestrated_workflow(session, COMMAND_REQUEST)


async def test_chat_integration():
    """A chat message is answered with a non-empty reply."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await chat_reply(session, "find tools that would require to do network scan")
