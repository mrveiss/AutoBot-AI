# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat turn queue is bounded, with a policy per message class (#23256)."""

import asyncio

import pytest

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.eventually import eventually
from chat_workflow import turn_control


def _queue(maxsize: int) -> BoundedEventQueue:
    return BoundedEventQueue(maxsize, drop_namespace="queues", drop_reason="turn_progress_dropped_oldest")


def test_progress_messages_drop_oldest_and_keep_the_newest():
    queue = _queue(2)
    for n in range(3):
        turn_control.emit_turn_message(queue, {"type": "thought", "content": str(n)})

    assert [queue.get_nowait()["content"] for _ in range(2)] == ["1", "2"]


def test_sync_content_is_never_dropped_even_past_the_bound():
    queue = _queue(1)
    for n in range(3):
        turn_control.emit_turn_message(queue, {"type": "response", "content": str(n)})

    assert [queue.get_nowait()["content"] for _ in range(3)] == ["0", "1", "2"]


@pytest.mark.asyncio
async def test_async_content_blocks_the_producer_instead_of_dropping():
    queue = _queue(1)
    await turn_control.emit_turn_message_async(queue, {"type": "response", "content": "a"})

    blocked = asyncio.create_task(turn_control.emit_turn_message_async(queue, {"type": "response", "content": "b"}))
    await eventually(lambda: queue.waiting_putters, watch=blocked)  # the producer is parked waiting for room
    assert not blocked.done()
    assert (await queue.get())["content"] == "a"
    await asyncio.wait_for(blocked, 1)
    assert (await queue.get())["content"] == "b"


def test_turn_queue_bound_is_env_backed_and_positive():
    assert turn_control.TURN_QUEUE_MAX >= 1


@pytest.mark.parametrize("kind", ["approval_required", "error", "cancelled", "status", "response", "command_output"])
def test_terminal_approval_and_content_types_are_never_progress(kind):
    assert turn_control._is_progress({"type": kind, "content": "x"}) is False


@pytest.mark.parametrize("kind", ["thought", "planning"])
def test_a_streaming_reasoning_chunk_is_content_not_progress(kind):
    """Reasoning tokens are typed thought/planning with metadata.streaming (manager.py); dropping one corrupts the text."""
    assert turn_control._is_progress({"type": kind, "metadata": {"streaming": True}}) is False
    assert turn_control._is_progress({"type": kind, "metadata": {}}) is True


def test_a_message_object_is_classified_like_its_dict():
    from async_chat_workflow import WorkflowMessage

    assert turn_control._is_progress(WorkflowMessage(type="debug", content="d")) is True
    assert turn_control._is_progress(WorkflowMessage(type="approval_required", content="a")) is False


@pytest.mark.parametrize("metadata", [None, "streaming", ["streaming"], 7])
def test_non_dict_metadata_is_not_streaming(metadata):
    assert turn_control._is_progress({"type": "thought", "metadata": metadata}) is True


def test_streaming_metadata_is_content():
    assert turn_control._is_progress({"type": "thought", "metadata": {"streaming": True}}) is False


@pytest.mark.asyncio
async def test_a_legacy_terminal_error_is_admitted_past_a_full_queue_without_blocking():
    queue = _queue(1)
    await turn_control.emit_turn_message_async(queue, {"type": "response", "content": "a"})

    await asyncio.wait_for(turn_control.emit_turn_message_async(queue, {"type": "error", "content": "boom"}), 0.5)

    assert [(await queue.get())["type"], (await queue.get())["type"]] == ["response", "error"]
