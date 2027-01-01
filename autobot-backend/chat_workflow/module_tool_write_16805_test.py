# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A tool call that has begun writing is not cut off by a cancel (#16805)."""

import asyncio

import pytest

from chat_workflow import module_tool_handler
from chat_workflow.tool_permission_gate import dispatch_bridge_call


@pytest.mark.asyncio
async def test_a_cancel_during_a_module_tool_lets_its_write_finish(monkeypatch):
    started, gate = asyncio.Event(), asyncio.Event()
    written: list = []

    async def dispatch(tool_name, params, company_id, user_id):
        started.set()
        await gate.wait()
        written.append(tool_name)
        return {"entity_type": "item"}

    monkeypatch.setattr(module_tool_handler.connections, "require", lambda _name: dispatch)
    task = asyncio.create_task(module_tool_handler._run_module_tool("create_item", {}, "c", "u", []))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert written == ["create_item"]


@pytest.mark.asyncio
async def test_a_cancel_during_an_mcp_bridge_call_lets_it_finish():
    started, gate = asyncio.Event(), asyncio.Event()
    written: list = []

    class Dispatcher:
        async def dispatch(self, tool_name, arguments, **_kwargs):
            started.set()
            await gate.wait()
            written.append(tool_name)
            return {"success": True}

    task = asyncio.create_task(dispatch_bridge_call(Dispatcher(), "write_note", {}, "user", None, "s", {}))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert written == ["write_note"]
