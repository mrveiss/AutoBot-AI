#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The workflow orchestration walk-through, as tests that assert on what the live backend returns (#23563).

This file was a demonstration script with no collectible test, so nothing in it could fail. Each former demo is now a
test. The chat turn and the plans need an LLM provider behind the backend; without one they fail, they do not skip.
"""

import re

import aiohttp

from tests.test_helpers import live_auth_headers, live_backend_url
from tests.test_live_backend_flows import COMMAND_REQUEST, chat_reply, orchestrated_workflow


async def test_simple_query():
    """A simple chat query is answered with the right result."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        reply = await chat_reply(session, "What is 17 + 25? Reply with the number in digits.")
    assert re.search(r"\b42\b", reply), f"the sum was answered wrongly: {reply!r}"


async def test_command_workflow():
    """A request that needs commands is planned and reported."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await orchestrated_workflow(session, COMMAND_REQUEST)


async def test_complex_workflow():
    """A security request is planned with steps."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        await orchestrated_workflow(session, "I need to scan my network for security vulnerabilities")


async def test_workflow_management():
    """The workflow list answers 200 with a count and a list."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        async with session.get(live_backend_url() + "/api/workflow/workflows") as response:
            assert response.status == 200, f"listing workflows answered {response.status}"
            data = await response.json()
    assert isinstance(data.get("active_workflows"), int), data
    assert isinstance(data.get("workflows"), list), data
