# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SentimentAnalysisAgent working-memory ownership (#16968).

The ``session_id`` in a request's ``context`` is caller-supplied (a peer, on the A2A path), so
the agent reads and writes working memory only for a session the request's verified user owns.
"""

from unittest.mock import AsyncMock

import pytest

from agents.sentiment_analysis_agent import SentimentAnalysisAgent
from memory import session_binding
from memory.session_binding import stamp_trusted_user

OWN, OTHER = "sess-own", "sess-other"
OWNERS = {OWN: "alice", OTHER: "bob"}


class _ChatHistory:
    async def get_session_owner(self, session_id):
        return OWNERS.get(session_id)


def _agent():
    agent = SentimentAnalysisAgent.__new__(SentimentAnalysisAgent)
    memory = AsyncMock()
    memory.working_memory.get.return_value = "positive"
    agent._memory_manager = memory
    return agent, memory.working_memory


@pytest.fixture(autouse=True)
def _chat_history(monkeypatch):
    monkeypatch.setattr(session_binding, "_chat_history_manager", lambda: _ChatHistory())


def _ctx(session_id, verified_user="alice", claimed=None):
    context = {"session_id": session_id, **({"_verified_user_id": claimed} if claimed else {})}
    return stamp_trusted_user(context, verified_user)


@pytest.mark.asyncio
async def test_read_of_another_sessions_memory_is_refused():
    agent, wm = _agent()
    out = await agent._before_process(_ctx(OTHER))
    wm.get.assert_not_awaited()
    assert "sentiment_history" not in out


@pytest.mark.asyncio
async def test_write_to_another_sessions_memory_is_refused():
    agent, wm = _agent()
    await agent._after_process(_ctx(OTHER), {"response": "negative"})
    wm.store.assert_not_awaited()


@pytest.mark.asyncio
async def test_own_session_reads_and_writes():
    agent, wm = _agent()
    out = await agent._before_process(_ctx(OWN))
    await agent._after_process(_ctx(OWN), {"response": "negative"})
    wm.get.assert_awaited_once_with(OWN, "sentiment_history")
    assert out["sentiment_history"] == "positive"
    wm.store.assert_awaited_once_with(OWN, "sentiment_history", "negative")


@pytest.mark.asyncio
async def test_a_caller_claimed_user_is_overwritten_not_trusted():
    agent, wm = _agent()
    await agent._before_process(_ctx(OTHER, verified_user="alice", claimed="bob"))
    wm.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_verified_user_fails_closed_even_for_a_claimed_owner():
    agent, wm = _agent()
    context = _ctx(OTHER, verified_user=None, claimed="bob")
    await agent._before_process(context)
    await agent._after_process(context, {"response": "x"})
    wm.get.assert_not_awaited()
    wm.store.assert_not_awaited()


@pytest.mark.asyncio
async def test_unreadable_owner_fails_closed(monkeypatch):
    class _Broken:
        async def get_session_owner(self, session_id):
            raise RuntimeError("unreadable")

    monkeypatch.setattr(session_binding, "_chat_history_manager", lambda: _Broken())
    agent, wm = _agent()
    await agent._before_process(_ctx(OWN))
    wm.get.assert_not_awaited()
