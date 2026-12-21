#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Workflow API endpoints, asserted on what the live backend returns (#23563).

The chat turn needs an LLM provider behind the backend; without one that test fails, it does not skip.
"""

import sys
import time
from pathlib import Path

import aiohttp
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests.test_helpers import live_backend_url

EXECUTE_REQUESTS = [
    "What is 2+2?",
    "Find information about Python libraries",
    "How do I install Docker?",
    "find tools that would require to do network scan",
]


async def test_workflow_endpoints():
    """List, execute and status endpoints answer 200 and agree on the workflow they created."""
    base_url = live_backend_url() + "/api/workflow"
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{base_url}/workflows") as response:
            assert response.status == 200, f"GET /workflows answered {response.status}"
            assert "active_workflows" in await response.json()

        request = {"user_message": "find tools that would require to do network scan", "auto_approve": True}
        async with session.post(f"{base_url}/execute", json=request) as response:
            assert response.status == 200, f"POST /execute answered {response.status}: {await response.text()}"
            result = await response.json()
        assert result.get("success") is True, f"the execute result is not a success: {result}"
        workflow_id = result.get("workflow_id")
        assert workflow_id, f"the execute result carries no workflow id: {result}"

        async with session.get(f"{base_url}/workflow/{workflow_id}/status") as response:
            assert response.status == 200, f"the status endpoint answered {response.status}"
            status = await response.json()
        assert status.get("status"), f"the workflow status carries no state: {status}"
        assert status.get("total_steps", 0) >= 1


async def test_chat_integration_with_workflows():
    """A chat message is answered 200 with a non-empty response."""
    request = {"message": "find tools for network scanning", "chatId": f"test_chat_{int(time.time())}"}
    async with aiohttp.ClientSession() as session:
        async with session.post(live_backend_url() + "/api/chat", json=request) as response:
            assert response.status == 200, f"POST /api/chat answered {response.status}: {await response.text()}"
            result = await response.json()
    assert (result.get("response") or "").strip(), f"the chat turn returned no response: {result}"


@pytest.mark.parametrize("message", EXECUTE_REQUESTS)
async def test_workflow_orchestration_classifies_requests(message):
    """Every request is accepted; one classified as orchestration carries a plan with agents and steps."""
    base_url = live_backend_url() + "/api/workflow"
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{base_url}/execute", json={"user_message": message, "auto_approve": True}
        ) as response:
            assert response.status == 200, f"{message!r} answered {response.status}: {await response.text()}"
            result = await response.json()
    assert result.get("type"), f"the result for {message!r} carries no type: {result}"
    if result["type"] == "workflow_orchestration":
        plan = result.get("workflow_response", {})
        assert plan.get("message_classification"), f"the plan for {message!r} is unclassified: {plan}"
        if plan["message_classification"] == "complex":
            assert plan.get("agents_involved"), "a complex plan names no agents"
            assert plan.get("planned_steps"), "a complex plan has no steps"
