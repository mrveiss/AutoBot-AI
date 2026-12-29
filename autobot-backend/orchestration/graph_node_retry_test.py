# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Graph node retries run on the shared retry primitive (#17855)."""

from unittest.mock import AsyncMock, patch

import pytest

from orchestration import graph_runner
from orchestration.graph_node_retry import BackoffMode, NodeRetryConfig
from orchestration.graph_runner import (
    END,
    START,
    AutoBotGraph,
    GraphRunner,
    StepEventEmitter,
    StepEventType,
)


def _graph(node, retry: NodeRetryConfig):
    builder = AutoBotGraph()
    builder.add_node("work", node, retry=retry)
    builder.add_edge(START, "work")
    builder.add_edge("work", END)
    events = []

    async def sink(event):
        events.append(event)

    emitter = StepEventEmitter()
    emitter.add_sink(sink)
    runner = GraphRunner(builder.compile(), graph_id="t", emitter=emitter, enable_checkpoints=False)
    return runner, events


@pytest.mark.asyncio
async def test_node_retries_go_through_the_shared_primitive_with_the_same_delays():
    calls = []

    async def node(state, config):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("not yet")
        return {"done": True}

    runner, events = _graph(node, NodeRetryConfig(max_retries=2, backoff_mode=BackoffMode.LINEAR, base_delay_s=3.0))
    wrapped = AsyncMock(wraps=graph_runner.retry_with_backoff)
    with patch.object(graph_runner, "retry_with_backoff", wrapped), patch("asyncio.sleep", AsyncMock()) as sleep:
        state = await runner.run({})

    assert state["done"] is True
    wrapped.assert_awaited_once()
    assert [call.args[0] for call in sleep.await_args_list] == [3.0, 6.0]
    assert [e.metadata["delay_s"] for e in events if e.event_type == StepEventType.NODE_RETRY] == [3.0, 6.0]
    assert [e.attempt for e in events if e.event_type == StepEventType.NODE_START] == [1, 2, 3]


@pytest.mark.asyncio
async def test_the_last_error_keeps_its_cause():
    cause = KeyError("inner")

    async def node(state, config):
        raise RuntimeError("outer") from cause

    runner, events = _graph(node, NodeRetryConfig(max_retries=1, base_delay_s=0.0))
    with pytest.raises(RuntimeError) as raised:
        await runner.run({})

    assert raised.value.__cause__ is cause
    assert len([e for e in events if e.event_type == StepEventType.NODE_ERROR]) == 2
