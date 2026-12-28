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
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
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


def _failing(step: str, error: BaseException) -> mcp_client.MCPClient:
    client = mcp_client.MCPClient("http://127.0.0.1:1/mcp")
    steps = {"send": AsyncMock(), "receive": AsyncMock(), step: AsyncMock(side_effect=error)}
    client._transport = MagicMock(**steps)
    return client


def _status(code: int) -> aiohttp.ClientResponseError:
    return aiohttp.ClientResponseError(MagicMock(), (), status=code)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step", "error"),
    [
        ("send", aiohttp.ServerDisconnectedError()),
        ("send", ConnectionResetError()),
        ("receive", EOFError()),
        ("receive", json.JSONDecodeError("bad", "", 0)),
        ("send", _status(504)),
        ("send", TimeoutError()),
        ("receive", mcp_transport.MCPNoReply()),
    ],
    ids=["dropped", "reset", "stdio-eof", "unreadable", "gateway-timeout", "reply-timeout", "no-reply"],
)
async def test_a_tool_call_lost_after_sending_may_have_run(step, error) -> None:
    with pytest.raises(mcp_client.MCPCallLost, match="may have run; do not repeat it"):
        await _failing(step, error).call_tool("t")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [aiohttp.ConnectionTimeoutError(), ConnectionError(), _status(500), RuntimeError("not connected")],
    ids=["connect-timeout", "a-listing", "server-error", "not-connected"],
)
async def test_a_call_that_did_not_run_says_nothing_of_it(error) -> None:
    listing = isinstance(error, ConnectionError) and not isinstance(error, aiohttp.ClientError)
    client = _failing("send", error)

    with pytest.raises(type(error)) as raised:
        await (client.list_prompts() if listing else client.call_tool("t"))
    assert not isinstance(raised.value, mcp_client.MCPCallLost)


@pytest.mark.asyncio
async def test_a_connect_has_its_own_time_limit_so_that_it_is_told_apart() -> None:
    response = MagicMock(status=202)
    opened = MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=False))
    pooled = MagicMock(tracked_request=MagicMock(return_value=opened))

    with patch.object(mcp_transport, "get_http_client", return_value=pooled):
        await mcp_transport.StreamableHTTPTransport("http://127.0.0.1:1/mcp").send({"id": 1, "method": "m"})

    assert pooled.tracked_request.call_args.kwargs["timeout"].sock_connect
