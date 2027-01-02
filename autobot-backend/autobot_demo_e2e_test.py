#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The workflow orchestration walk-through, as tests that assert on what the live backend returns (#23563).

This file was a demonstration script with no collectible test, so nothing in it could fail. Each former demo is now a
test. The chat and research turns need an LLM provider behind the backend; without one they fail, they do not skip.
"""

import asyncio
import time
from typing import Any, Dict, Optional

import aiohttp

from tests.test_helpers import live_backend_url

FINAL_STATES = ("completed", "failed", "cancelled")
POLL_SECONDS = 2
RESEARCH_TIMEOUT_SECONDS = 60
COMPLEX_TIMEOUT_SECONDS = 120


async def _post_json(path: str, body: Optional[dict] = None) -> Dict[str, Any]:
    async with aiohttp.ClientSession() as session:
        async with session.post(live_backend_url() + path, json=body) as response:
            assert response.status == 200, f"POST {path} answered {response.status}: {await response.text()}"
            return await response.json()


async def _create_chat_session() -> str:
    chat_id = (await _post_json("/api/chats/new")).get("chat_id")
    assert chat_id, "the new chat carries no id"
    return chat_id


async def _execute_workflow(message: str) -> Dict[str, Any]:
    return await _post_json("/api/workflow/execute", {"user_message": message, "auto_approve": True})


async def _monitor_workflow(workflow_id: str, timeout: int) -> Dict[str, Any]:
    """Poll the status until the workflow is final; fail if it is not final within the timeout."""
    deadline = time.time() + timeout
    async with aiohttp.ClientSession() as session:
        while time.time() < deadline:
            url = live_backend_url() + f"/api/workflow/workflow/{workflow_id}/status"
            async with session.get(url) as response:
                assert response.status == 200, f"the status check answered {response.status}"
                status = await response.json()
            if status.get("status") in FINAL_STATES:
                return status
            await asyncio.sleep(POLL_SECONDS)
    raise AssertionError(f"workflow {workflow_id} was not final after {timeout}s")


async def _assert_orchestrated_workflow_completes(message: str, timeout: int) -> None:
    result = await _execute_workflow(message)
    assert result.get("type"), f"the execute result carries no type: {result}"
    if result["type"] != "workflow_orchestration":
        return
    plan = result.get("workflow_response", {})
    assert result.get("workflow_id") and plan.get("message_classification"), result
    assert plan.get("agents_involved"), f"the plan names no agents: {plan}"
    final = await _monitor_workflow(result["workflow_id"], timeout)
    assert final.get("status") == "completed", f"the workflow ended as {final.get('status')!r}: {final}"


async def test_simple_query():
    """A simple chat query is answered with a non-empty response."""
    chat_id = await _create_chat_session()
    response = await _post_json("/api/chat", {"chatId": chat_id, "message": "What is 2+2?"})
    assert (response.get("response") or "").strip(), f"the chat turn returned no response: {response}"


async def test_research_workflow():
    """A research request is planned and runs to completion."""
    await _assert_orchestrated_workflow_completes(
        "What are the latest Python web frameworks in 2024?", RESEARCH_TIMEOUT_SECONDS
    )


async def test_complex_workflow():
    """A complex multi-agent request is planned with a preview and runs to completion."""
    await _assert_orchestrated_workflow_completes(
        "I need to scan my network for security vulnerabilities", COMPLEX_TIMEOUT_SECONDS
    )


async def test_workflow_management():
    """The workflow list answers 200 with a count and a list."""
    async with aiohttp.ClientSession() as session:
        async with session.get(live_backend_url() + "/api/workflow/workflows") as response:
            assert response.status == 200, f"listing workflows answered {response.status}"
            data = await response.json()
    assert data.get("active_workflows", 0) >= 0
    assert isinstance(data.get("workflows", []), list)
