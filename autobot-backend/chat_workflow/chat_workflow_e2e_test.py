#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Chat and workflow integration against a live backend, asserted on what it returns (#23563).

The chat turns need an LLM provider behind the backend; without one they fail, they do not skip.
"""

import aiohttp
import pytest

from tests.test_helpers import live_backend_url

CHAT_MESSAGES = [
    "What is 2+2?",
    "What are the latest Python web frameworks in 2024?",
    "How do I install Docker on Ubuntu?",
    "I need tools to scan my network for security vulnerabilities",
]


@pytest.mark.parametrize("message", CHAT_MESSAGES)
async def test_chat_workflow(message):
    """A message sent to a fresh chat is answered 200 with a non-empty response, and workflows stay listable."""
    async with aiohttp.ClientSession() as session:
        async with session.post(live_backend_url() + "/api/chats/new") as response:
            assert response.status == 200, f"creating a chat answered {response.status}"
            chat_id = (await response.json()).get("chat_id")
        assert chat_id, "the new chat carries no id"

        request = {"chatId": chat_id, "message": message}
        async with session.post(live_backend_url() + "/api/chat", json=request) as response:
            assert response.status == 200, f"{message!r} answered {response.status}: {await response.text()}"
            result = await response.json()
        assert (result.get("response") or "").strip(), f"{message!r} returned no response: {result}"

        async with session.get(live_backend_url() + "/api/workflow/workflows") as response:
            assert response.status == 200, f"listing workflows answered {response.status}"
            workflows = await response.json()
        assert workflows.get("active_workflows", 0) >= 0
        assert isinstance(workflows.get("workflows", []), list)


async def test_direct_workflow_execution():
    """Executing a workflow directly answers 200; an orchestration result carries an id and a classified plan."""
    request = {"user_message": "find network scanning tools", "auto_approve": True}
    async with aiohttp.ClientSession() as session:
        async with session.post(live_backend_url() + "/api/workflow/execute", json=request) as response:
            assert response.status == 200, f"execute answered {response.status}: {await response.text()}"
            result = await response.json()
    assert result.get("type"), f"the execute result carries no type: {result}"
    if result["type"] == "workflow_orchestration":
        assert result.get("workflow_id"), f"an orchestration result carries no workflow id: {result}"
        plan = result.get("workflow_response", {})
        assert plan.get("message_classification"), f"the plan is unclassified: {plan}"
        assert plan.get("agents_involved"), f"the plan names no agents: {plan}"
