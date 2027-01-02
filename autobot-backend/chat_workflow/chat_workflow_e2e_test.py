#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Chat and workflow integration against a live backend, asserted on what it returns (#23563).

The chat turns and the plan need an LLM provider behind the backend; without one they fail, they do not skip.
"""

import aiohttp
import pytest

from tests.test_helpers import live_auth_headers, live_backend_url
from tests.test_live_backend_flows import COMMAND_REQUEST, chat_reply, orchestrated_workflow

CHAT_MESSAGES = [
    "What is 2+2?",
    "What are the latest Python web frameworks in 2024?",
    "How do I install Docker on Ubuntu?",
    "I need tools to scan my network for security vulnerabilities",
]


@pytest.mark.parametrize("message", CHAT_MESSAGES)
async def test_chat_workflow(message):
    """A message sent to a fresh chat gets a non-empty reply, and workflows stay listable."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await chat_reply(session, message)

        async with session.get(live_backend_url() + "/api/workflow/workflows") as response:
            assert response.status == 200, f"listing workflows answered {response.status}"
            workflows = await response.json()
        assert workflows.get("active_workflows", 0) >= 0
        assert isinstance(workflows.get("workflows", []), list)


async def test_direct_workflow_execution():
    """A request that needs commands is planned and then reported by the backend."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await orchestrated_workflow(session, COMMAND_REQUEST)
