#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The workflow system against a live backend, asserted on what it returns (#23563).

The chat turn needs an LLM provider behind the backend; without one that test fails, it does not skip. The research
agent probe that used to follow the workflow checks dialed the open internet through an in-process agent and printed
its failure; the agent is covered by its own tests, not here.
"""

import asyncio
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests.test_helpers import live_backend_url

MONITOR_CHECKS = 10
MONITOR_INTERVAL_SECONDS = 2
FINAL_STATES = ("completed", "failed", "cancelled")


async def _monitor_workflow(session, base_url, workflow_id) -> str:
    """Poll the workflow status until it is final or the checks run out; return the last state seen."""
    state = "unknown"
    for attempt in range(MONITOR_CHECKS):
        async with session.get(f"{base_url}/api/workflow/workflow/{workflow_id}/status") as response:
            assert response.status == 200, f"the status check answered {response.status}"
            state = (await response.json()).get("status", "unknown")
        if state in FINAL_STATES:
            break
        if attempt < MONITOR_CHECKS - 1:
            await asyncio.sleep(MONITOR_INTERVAL_SECONDS)
    return state


async def test_live_workflow_system():
    """The backend answers, lists workflows, and a submitted workflow is planned and tracked to a state."""
    base_url = live_backend_url()
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{base_url}/api/hello") as response:
            assert response.status == 200, f"/api/hello answered {response.status}"
            assert await response.json()

        async with session.get(f"{base_url}/api/workflow/workflows") as response:
            assert response.status == 200, f"/api/workflow/workflows answered {response.status}"
            assert "active_workflows" in await response.json()

        request = {"user_message": "find tools that would require to do network scan", "auto_approve": True}
        async with session.post(f"{base_url}/api/workflow/execute", json=request) as response:
            assert response.status == 200, f"execute answered {response.status}: {await response.text()}"
            result = await response.json()

        assert result.get("type"), f"the execute result carries no type: {result}"
        if result.get("workflow_id"):
            state = await _monitor_workflow(session, base_url, result["workflow_id"])
            assert state != "failed", f"workflow {result['workflow_id']} failed"
        else:
            assert result.get("type") == "workflow_orchestration", f"neither an id nor a plan came back: {result}"
            plan = result.get("workflow_response", {})
            assert plan.get("message_classification"), f"the plan is unclassified: {plan}"
            assert plan.get("agents_involved"), f"the plan names no agents: {plan}"


async def test_chat_integration():
    """The chat endpoint answers 200 with a non-empty response."""
    request = {"message": "find tools that would require to do network scan"}
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{live_backend_url()}/api/chat", json=request) as response:
            assert response.status == 200, f"/api/chat answered {response.status}: {await response.text()}"
            result = await response.json()
    assert (result.get("response") or "").strip(), f"the chat turn returned no response: {result}"
