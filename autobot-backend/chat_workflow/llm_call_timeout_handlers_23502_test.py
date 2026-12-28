# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A per-call LLM timeout propagates out of both manager handlers instead of being yielded as an error (#23502).

``except LlmCallTimeout: raise`` sits ahead of ``except Exception`` in the continuation loop and the legacy handler;
turn control classifies the timeout (log + TIMEOUT_MESSAGE), so a handler that swallowed it would yield a generic
error message and the classification would never run.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from chat_workflow import manager as manager_module
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.turn_control import LlmCallTimeout

pytestmark = pytest.mark.asyncio


def _timeout() -> LlmCallTimeout:
    return LlmCallTimeout("AUTOBOT_CHAT_LLM_CALL_TIMEOUT_SECONDS", 7.0)


@pytest.fixture
def chat(monkeypatch):
    @asynccontextmanager
    async def raising_post(_http, _url, _payload):
        raise _timeout()
        yield  # pragma: no cover - makes this an async context manager

    monkeypatch.setattr(manager_module, "capped_llm_post", raising_post)
    monkeypatch.setattr("autobot_shared.http_client.get_http_client", lambda: object())
    chat = ChatWorkflowManager.__new__(ChatWorkflowManager)
    chat._create_llm_error_message = MagicMock(name="_create_llm_error_message")
    chat._create_processing_error_message = MagicMock(name="_create_processing_error_message")

    async def _llm_call(*_a, **_k):
        async with manager_module.capped_llm_post(None, "http://llm", {}):
            yield "unreachable"

    chat._run_llm_iterations = _llm_call
    chat._initialize_chat_session = _async_value((None, "t", False))
    chat._persist_user_message = _async_value(None)
    chat._process_special_intents = _no_intents
    chat._execute_llm_workflow = _llm_call
    return chat


def _async_value(value):
    async def _fn(*_a, **_k):
        return value

    return _fn


async def _no_intents(*_a, **_k):
    return
    yield  # pragma: no cover - an async generator that yields no intent


async def test_the_continuation_loop_propagates_the_call_timeout(chat):
    ctx = SimpleNamespace(workflow_messages=[])
    yielded = []
    with pytest.raises(LlmCallTimeout):
        async for item in chat._execute_llm_continuation_loop(ctx):
            yielded.append(item)
    assert yielded == []
    chat._create_llm_error_message.assert_not_called()


async def test_the_legacy_handler_propagates_the_call_timeout(chat):
    yielded = []
    with pytest.raises(LlmCallTimeout):
        async for item in chat._process_message_stream_legacy("s1", "hi"):
            yielded.append(item)
    assert yielded == []
    chat._create_processing_error_message.assert_not_called()
