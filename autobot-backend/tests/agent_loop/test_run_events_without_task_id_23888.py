# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A run's events go to its task channel, and nowhere when it has no task id (#23888)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import agent_loop.loop as loop_module
from agent_loop.loop import AgentLoop
from agent_loop.types import AgentLoopConfig, LoopState, TaskContext
from events.event_types import HUMAN_ANSWER_RECEIVED, HUMAN_QUESTION, STEERING_RECEIVED, VERIFIER_VERDICT


async def _publish_all_four(task_id: str | None) -> list[tuple[str, str]]:
    """Steer, ask, answer and record a verdict; return each (channel, event type) published."""
    stream = MagicMock(publish=AsyncMock(), get_latest=AsyncMock(return_value=[]))
    loop = AgentLoop(event_stream=stream, config=AgentLoopConfig(log_iterations=False))
    loop._current_context = TaskContext(task_id=task_id, description="d") if task_id else None
    loop._state = LoopState.RUNNING
    publish = AsyncMock()
    slack = MagicMock(ask_human=AsyncMock())
    verdict = MagicMock(tool_name="bash")
    verdict.to_dict.return_value = {"verdict": "PASS"}
    with (
        patch.object(loop_module, "_bus_publish_event", new=publish),
        patch.object(loop_module, "get_slack_hook", return_value=slack),
        patch.object(loop_module, "resolve_slack_approvers", new=AsyncMock(return_value=[])),
        patch.object(loop, "_checkpoint_question", new=AsyncMock()),
        patch.object(loop, "_clear_question_checkpoint", new=AsyncMock()),
        patch.object(loop, "_drain_answer_stream", new=AsyncMock(return_value="yes")),
        patch.object(loop, "_drain_answer_queue", new=AsyncMock(return_value="yes")),
    ):
        await loop.steer("s1", "guidance")
        await loop._drain_steering_inbox()
        await loop.ask_human("Proceed?", question_id_override="q1")
        await loop._record_verifier_verdict(verdict)
    return [(call.args[0], call.args[1]) for call in publish.await_args_list]


@pytest.mark.asyncio
async def test_a_run_without_a_task_id_publishes_none_of_the_four() -> None:
    assert await _publish_all_four(None) == []


@pytest.mark.asyncio
async def test_a_run_with_a_task_id_publishes_all_four_to_its_channel() -> None:
    assert await _publish_all_four("t1") == [
        ("task:t1", event) for event in (STEERING_RECEIVED, HUMAN_QUESTION, HUMAN_ANSWER_RECEIVED, VERIFIER_VERDICT)
    ]


@pytest.mark.asyncio
async def test_an_abstention_goes_to_the_run_task_channel() -> None:
    stream = MagicMock(publish=AsyncMock(), get_latest=AsyncMock(return_value=[]))
    loop = AgentLoop(event_stream=stream, config=AgentLoopConfig(think_on_completion=False, log_iterations=False))
    loop._current_context = TaskContext(task_id="t1", description="d")
    loop._abstained, loop._abstention_reason = True, "low confidence"
    publish = AsyncMock()

    with patch.object(loop_module, "_bus_publish_event", new=publish):
        await loop._finalize_task([])

    publish.assert_awaited_once()
    assert publish.await_args.args[0] == "task:t1"
