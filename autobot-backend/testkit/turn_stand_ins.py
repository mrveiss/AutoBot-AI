# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat, a graph and the Redis around them, for the tests of one chat turn replacing another (#16805)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import chat_history
from chat_workflow import graph as graph_module
from chat_workflow import turn_cancel_bus, turn_control, turn_marks
from chat_workflow.user_message_store import persist_user_message
from tests.helpers._fake_pubsub_redis import FakeRedis


@pytest.fixture
def turn_redis(monkeypatch, fake_turn_claims):
    """The cancel bus, the newest-message key and the thread claim, shared by the simulated workers."""
    import fakeredis.aioredis

    bus, keys = FakeRedis(), fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(turn_cancel_bus, "get_async_redis_client", AsyncMock(return_value=bus))
    monkeypatch.setattr(turn_marks, "get_async_redis_client", AsyncMock(return_value=keys))
    monkeypatch.setattr(graph_module, "delete_thread_checkpoints", AsyncMock())
    return SimpleNamespace(bus=bus, keys=keys, claims=fake_turn_claims)


@pytest.fixture
def chat(monkeypatch):
    """The stored chat: the person's messages and the other entries, in the order written."""
    stored: list = []

    class _History:
        async def load_session(self, _session_id):
            return []

        async def add_message(self, sender, text, **_):
            stored.append(text)

    monkeypatch.setattr(chat_history, "ChatHistoryManager", _History)
    return stored


class Manager:
    _persist_user_message = persist_user_message

    def __init__(self, stored: list):
        self.stored = stored

    async def _persist_workflow_messages(self, _session_id, messages, _responses, **_):
        self.stored.extend(m.content for m in messages)


class StandInGraph:
    """*run* stands for the graph's nodes; ``values`` for the thread's checkpoint."""

    def __init__(self, run=None):
        self.run, self.values, self.runs = run, {}, 0
        self.started = asyncio.Event()

    async def aget_state(self, _config):
        return SimpleNamespace(values=self.values, next=("generate_response",) if self.values else ())

    async def ainvoke(self, graph_input, config):
        self.runs += 1
        self.started.set()
        if self.run is not None:
            await self.run(self, graph_input)
        return {}


async def hang(*_):
    await asyncio.Event().wait()


def send(manager, graph, message, user: str = "bob", session: str = "s") -> SimpleNamespace:
    """A request accepted by the route and its stream consumed, as its own task.

    *message* is the text of a new message; anything that is not a str is a resume's graph input.
    """
    out: list = []
    new = isinstance(message, str)

    async def request():
        await turn_marks.claim_turn(session, {"username": user}, new_message=new)
        graph_input = {"user_message": message} if new else message
        async for item in turn_control.stream_graph_turn(manager, graph, session, graph_input):
            out.append(item)

    return SimpleNamespace(task=asyncio.create_task(request()), out=out)


async def end(*sends):
    await turn_control.cancel_turn("s")
    await asyncio.wait_for(asyncio.gather(*(s.task for s in sends), return_exceptions=True), 5)
