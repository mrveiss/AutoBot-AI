# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23107: a slow webhook turn does not hold the request, and a chat's turns keep their order."""

import asyncio

import pytest

from services import channel_turn_order as order

pytestmark = pytest.mark.asyncio


def _turn(log: list, name: str, gate: asyncio.Event | None = None):
    async def _run() -> None:
        if gate is not None:
            await gate.wait()
        log.append(name)

    return _run


async def _settle() -> None:
    await asyncio.gather(*list(order.background))


async def test_a_slow_turn_returns_before_it_ends_and_later_turns_of_the_chat_follow_it() -> None:
    log, gate = [], asyncio.Event()

    await order.run_in_chat_order("c:1", _turn(log, "voice", gate), slow=True)
    await order.run_in_chat_order("c:1", _turn(log, "text"), slow=False)
    await order.run_in_chat_order("c:2", _turn(log, "other chat"), slow=False)
    assert log == ["other chat"]

    gate.set()
    await _settle()
    assert log == ["other chat", "voice", "text"]
    assert order._chats == {}


async def test_a_turn_that_is_not_slow_is_awaited_and_its_error_reaches_the_request() -> None:
    async def _fails() -> None:
        raise ValueError("x")

    with pytest.raises(ValueError):
        await order.run_in_chat_order("c:3", _fails, slow=False)
    assert order._chats == {}


async def test_with_the_background_full_the_request_waits(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_CHANNEL_BACKGROUND_TURNS_MAX", "1")
    log, gate = [], asyncio.Event()
    await order.run_in_chat_order("c:4", _turn(log, "first", gate), slow=True)

    second = asyncio.create_task(order.run_in_chat_order("c:4", _turn(log, "second"), slow=True))
    await asyncio.wait({second}, timeout=0)
    assert not second.done() and len(order.background) == 1

    gate.set()
    await second
    await _settle()
    assert log == ["first", "second"]
