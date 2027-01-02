#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AutoBot with the containerized Playwright service, asserted on its own results (#23563).

Needs the browser worker (port from the SSOT config) and, for the research workflow and the chat turn, an LLM
provider behind the backend. A run without them fails here; it does not skip.
"""

import sys
from pathlib import Path

import aiohttp

from autobot_shared.ssot_config import config

sys.path.insert(0, str(Path(__file__).parent))
from services.browser_url_guard import browser_access
from tests.test_helpers import live_auth_headers, live_backend_url
from tests.test_live_backend_flows import chat_reply, orchestrated_workflow


def _browser_url(path: str) -> str:
    return f"http://localhost:{config.port.browser}{path}"  # canonical: ignore py-hardcoded-url


async def test_playwright_service():
    """The browser worker is healthy and navigates then reads a page through /automation (#19490)."""
    page_url = live_backend_url() + "/api/hello"  # first, so that a run without live services skips
    async with aiohttp.ClientSession() as session:
        async with session.get(_browser_url("/health")) as response:
            assert response.status == 200, f"the Playwright service answered {response.status}"
            health = await response.json()
        assert health.get("status"), f"the Playwright health carries no status: {health}"

        session_id = "playwright-integration-e2e"
        steps = (
            {"action": "navigate", "params": {"url": page_url}, "session_id": session_id},
            {"action": "get_text", "params": {"selector": "body"}, "session_id": session_id},
        )
        payload = {}
        for step in steps:
            # The public context refuses a loopback or private destination; the backend's own rule picks the access.
            request = {**step, **await browser_access(step["params"], internal_ok=True)}
            async with session.post(_browser_url("/automation"), json=request) as response:
                payload = await response.json()
                assert response.status == 200 and payload.get("success"), f"{step['action']} failed: {payload}"
        assert (payload.get("result", {}).get("text") or "").strip(), "the page text read back empty"


async def test_workflow_with_research():
    """A research request that needs commands is planned and reported."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await orchestrated_workflow(session, "find the network scanning tools installed on this machine")


async def test_chat_with_workflow():
    """A new chat accepts a workflow-triggering message and answers with a non-empty reply."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await chat_reply(session, "I need to scan my network for security vulnerabilities")
