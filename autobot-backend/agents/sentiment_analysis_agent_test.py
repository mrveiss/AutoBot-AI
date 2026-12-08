# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SentimentAnalysisAgent working-memory ownership (#16968).

The ``session_id`` in a request's ``context`` is caller-supplied (a peer, on the A2A path), so
the agent reads and writes working memory only for a session the request's verified user owns.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.base_agent_types import AgentRequest
from agents.sentiment_analysis_agent import SentimentAnalysisAgent
from agents.standardized_agent import ActionHandler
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


def _driven_agent():
    """An agent whose process_request runs for real with a stubbed handler (the hooks are the unit under test)."""
    agent, wm = _agent()
    agent.logger = MagicMock()
    agent.agent_type = "sentiment_analysis"
    agent._request_count = agent._error_count = 0
    agent._total_processing_time = 0.0
    agent._last_request_time = agent._last_error = None
    agent._async_stats_lock = asyncio.Lock()
    agent.handle_analyze_sentiment = AsyncMock(return_value={"status": "success", "response": "negative"})
    agent._action_handlers = {
        "analyze_sentiment": ActionHandler(handler_method="handle_analyze_sentiment", required_params=["text"])
    }
    return agent, wm


def _request(session_id, user_id, context_user=None):
    context = {"session_id": session_id, **({"_verified_user_id": context_user} if context_user else {})}
    return AgentRequest(
        request_id="r1",
        agent_type="sentiment_analysis",
        action="analyze_sentiment",
        payload={"text": "hi"},
        context=context,
        user_id=user_id,
    )


@pytest.mark.asyncio
async def test_process_request_context_user_without_request_user_is_refused():
    agent, wm = _driven_agent()
    response = await agent.process_request(_request(OTHER, None, context_user="bob"))
    assert response.status == "success"
    wm.get.assert_not_awaited()
    wm.store.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_request_owner_user_id_reads_and_writes():
    agent, wm = _driven_agent()
    response = await agent.process_request(_request(OWN, "alice"))
    assert response.status == "success"
    wm.get.assert_awaited_once_with(OWN, "sentiment_history")
    wm.store.assert_awaited_once_with(OWN, "sentiment_history", "negative")


@pytest.mark.asyncio
async def test_diary_label_uses_only_an_owned_session():
    agent, _ = _agent()
    agent.AGENT_ID = "sentiment_analysis"
    result = {"status": "success"}
    await agent._after_success(result, _ctx(OWN), OWN)
    await agent._after_success(result, _ctx(OTHER), OTHER)
    entries = [call.args[2] for call in agent._memory_manager.agent_diary.write.await_args_list]
    assert entries[0].startswith(f"SESSION:{OWN}|")
    assert OTHER not in entries[1] and "SESSION:" not in entries[1]


@pytest.mark.asyncio
async def test_missing_chat_history_manager_fails_closed(monkeypatch):
    monkeypatch.setattr(session_binding, "_chat_history_manager", lambda: None)
    agent, wm = _agent()
    await agent._before_process(_ctx(OWN))
    wm.get.assert_not_awaited()
