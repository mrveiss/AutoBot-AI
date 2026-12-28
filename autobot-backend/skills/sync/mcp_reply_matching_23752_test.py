# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The MCP client takes only the reply that carries the id it is waiting for (#23752).

The server is a stand-in: a queue the test fills, or a list of stream lines.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest

from skills.sync import mcp_client, mcp_transport


class _Server(mcp_transport.MCPTransport):
    """Answers each request with what *script* gives for it, in that order."""

    def __init__(self, script) -> None:
        self.script, self.queue = script, asyncio.Queue()

    async def connect(self) -> None:
        pass

    async def send(self, request) -> None:
        for message in self.script(request):
            self.queue.put_nowait(message)

    async def receive(self):
        return await self.queue.get()

    async def close(self) -> None:
        pass


def _client(script, timeout: float = 5.0) -> mcp_client.MCPClient:
    client = mcp_client.MCPClient("http://127.0.0.1:1/mcp", timeout=timeout)
    client._transport = _Server(script)
    return client


def _answer(request, value: str) -> dict:
    return {"jsonrpc": "2.0", "id": request["id"], "result": value}


@pytest.mark.asyncio
async def test_a_late_reply_is_not_taken_for_the_next_request() -> None:
    sent: list[dict] = []

    def script(request):
        sent.append(request)
        return [] if len(sent) == 1 else [_answer(sent[0], "late"), _answer(request, "mine")]

    client = _client(script, timeout=0.05)
    with pytest.raises(TimeoutError):
        await client._call("tools/list")

    assert await client._call("tools/list") == "mine"


@pytest.mark.asyncio
async def test_what_the_server_sends_of_its_own_is_skipped_and_logged_without_text() -> None:
    def script(request):
        return [
            {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "MARK23752"}},
            {"jsonrpc": "2.0", "id": request["id"], "method": "sampling/createMessage"},
            {"jsonrpc": "2.0", "id": str(request["id"]), "result": "MARK23752"},
            ["MARK23752"],
            _answer(request, "mine"),
        ]

    with patch.object(mcp_client, "logger") as logged:
        assert await _client(script)._call("tools/list") == "mine"

    assert logged.warning.call_args.args[1] == 4 and "MARK23752" not in str(logged.mock_calls)


@pytest.mark.asyncio
async def test_other_messages_do_not_extend_the_time_limit() -> None:
    client = _client(lambda _request: [{"method": "notifications/progress"}] * 100_000, timeout=0.05)

    with pytest.raises(TimeoutError):
        await client._call("tools/list")


@pytest.mark.asyncio
async def test_two_calls_at_once_each_get_their_own_reply() -> None:
    client = _client(lambda request: [_answer(request, request["method"])])

    assert await asyncio.gather(client._call("a"), client._call("b")) == ["a", "b"]


@pytest.mark.asyncio
async def test_a_stream_gives_the_reply_and_not_what_comes_before_it() -> None:
    frames = [{"method": "notifications/progress"}, {"id": "7", "result": 1}, {"id": 7, "result": 2}]

    async def lines(_stream):
        for frame in frames:
            yield f"data: {json.dumps(frame)}"

    with patch.object(mcp_transport, "_iter_sse_lines", lines):
        assert await mcp_transport.StreamableHTTPTransport._first_sse_reply(None, 7) == {"id": 7, "result": 2}
