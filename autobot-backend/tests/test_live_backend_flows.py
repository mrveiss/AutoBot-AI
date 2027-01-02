# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The two flows several live-backend tests share: one chat turn, and one planned workflow (#23563).

Both need a session that carries the login (``live_auth_headers``) and an LLM provider behind the backend.
"""

from typing import Any, Dict

import aiohttp

from tests.test_helpers import live_backend_url
from type_defs.common import MessageTypes

#: A request whose plan carries a shell command; the backend refuses a plan that has none.
COMMAND_REQUEST = "list the files in the current directory"


async def chat_reply(session: aiohttp.ClientSession, message: str) -> str:
    """Create a chat, send *message* to it and return the model's reply, which is not empty."""
    base = live_backend_url()
    async with session.post(f"{base}/api/chat/sessions", json={}) as response:
        assert response.status == 201, f"creating a chat answered {response.status}: {await response.text()}"
        chat_id = ((await response.json()).get("data") or {}).get("id")
    assert chat_id, "the new chat carries no id"

    request = {"session_id": chat_id, "content": message}
    async with session.post(f"{base}/api/chat", json=request) as response:
        assert response.status == 200, f"{message!r} answered {response.status}: {await response.text()}"
        data = (await response.json()).get("data") or {}
    reply = data.get("content", "")
    assert reply.strip(), f"{message!r} returned an empty reply"
    # A failed or refused model call also answers 200 with a text; only a model's reply carries this type.
    kind = (data.get("metadata") or {}).get("message_type")
    assert kind == MessageTypes.LLM_RESPONSE.value, f"{message!r} was answered with a failure reply: {reply!r}"
    return reply


async def orchestrated_workflow(session: aiohttp.ClientSession, message: str) -> Dict[str, Any]:
    """Execute a request that needs commands and return the workflow the backend then reports for it.

    The planned steps wait for a confirmation, so nothing here waits for the workflow to complete.
    """
    base = live_backend_url()
    request = {"user_message": message, "auto_approve": True}
    async with session.post(f"{base}/api/workflow/execute", json=request) as response:
        assert response.status == 200, f"{message!r} answered {response.status}: {await response.text()}"
        result = await response.json()
    assert result.get("type") == "workflow_orchestration", f"{message!r} was not planned: {result}"
    workflow_id = result.get("workflow_id")
    assert workflow_id, f"the plan for {message!r} carries no workflow id: {result}"

    # The route as mounted; the `status_endpoint` field of the result spells the prefix with an underscore (#24655).
    async with session.get(f"{base}/api/workflow-automation/workflow_status/{workflow_id}") as response:
        assert response.status == 200, f"the status of {workflow_id} answered {response.status}"
        workflow = (await response.json()).get("workflow") or {}
    assert workflow.get("workflow_id") == workflow_id, f"the status is of another workflow: {workflow}"
    assert workflow.get("total_steps", 0) >= 1, f"the workflow has no steps: {workflow}"
    return workflow
