#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AutoBot with the containerized Playwright service, asserted on its own results (#23563).

Needs the browser worker (port from the SSOT config) and, for the research workflow and the chat turn, an LLM
provider behind the backend. A run without them fails here; it does not skip.
"""

import asyncio
import sys
from pathlib import Path

import aiohttp

from autobot_shared.ssot_config import config

sys.path.insert(0, str(Path(__file__).parent))
from tests.test_helpers import live_backend_url

WORKFLOW_POLL_ATTEMPTS = 30
WORKFLOW_POLL_SECONDS = 2
TERMINAL_STATUSES = ("completed", "failed")


def _browser_url(path: str) -> str:
    return f"http://localhost:{config.port.browser}{path}"  # canonical: ignore py-hardcoded-url


async def test_playwright_service():
    """The browser worker is healthy and navigates then reads a page through /automation (#19490)."""
    async with aiohttp.ClientSession() as session:
        async with session.get(_browser_url("/health")) as response:
            assert response.status == 200, f"the Playwright service answered {response.status}"
            health = await response.json()
        assert health.get("status"), f"the Playwright health carries no status: {health}"

        session_id = "playwright-integration-e2e"
        steps = (
            {"action": "navigate", "params": {"url": live_backend_url() + "/api/hello"}, "session_id": session_id},
            {"action": "get_text", "params": {"selector": "body"}, "session_id": session_id},
        )
        payload = {}
        for step in steps:
            async with session.post(_browser_url("/automation"), json=step) as response:
                payload = await response.json()
                assert response.status == 200 and payload.get("success"), f"{step['action']} failed: {payload}"
        assert (payload.get("result", {}).get("text") or "").strip(), "the page text read back empty"


async def test_workflow_with_research():
    """A research workflow is accepted with a plan and reaches the completed state."""
    base_url = live_backend_url() + "/api/workflow"
    async with aiohttp.ClientSession() as session:
        request = {"user_message": "find the latest network scanning tools in 2024", "auto_approve": True}
        async with session.post(f"{base_url}/execute", json=request) as response:
            assert response.status == 200, f"workflow execution answered {response.status}: {await response.text()}"
            result = await response.json()
        workflow_id = result.get("workflow_id")
        assert workflow_id, f"the workflow carries no id: {result}"
        assert result.get("workflow_response", {}).get("agents_involved"), "the workflow plan names no agents"

        status = {}
        for _ in range(WORKFLOW_POLL_ATTEMPTS):
            await asyncio.sleep(WORKFLOW_POLL_SECONDS)
            async with session.get(f"{base_url}/workflow/{workflow_id}/status") as response:
                assert response.status == 200, f"the status endpoint answered {response.status}"
                status = await response.json()
            if status.get("status") in TERMINAL_STATUSES:
                break
        assert status.get("status") == "completed", f"the workflow ended as {status.get('status')!r}: {status}"


async def test_chat_with_workflow():
    """A new chat accepts a workflow-triggering message and answers with a non-empty response."""
    async with aiohttp.ClientSession() as session:
        async with session.post(live_backend_url() + "/api/chats/new") as response:
            assert response.status == 200, f"creating a chat answered {response.status}"
            chat_id = (await response.json()).get("chat_id")
        assert chat_id, "the new chat carries no id"

        request = {"chatId": chat_id, "message": "I need to scan my network for security vulnerabilities"}
        async with session.post(live_backend_url() + "/api/chat", json=request) as response:
            assert response.status == 200, f"the chat message answered {response.status}: {await response.text()}"
            result = await response.json()
        assert (result.get("response") or "").strip(), f"the chat turn returned no response: {result}"
