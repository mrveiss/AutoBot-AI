# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat turn queue is bounded, with a policy per message class (#23256)."""

import asyncio
import logging
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.eventually import eventually
from chat_workflow import turn_cancel_bus, turn_control
from tests.helpers._fake_pubsub_redis import FakeRedis


def _queue(maxsize: int) -> BoundedEventQueue:
    return BoundedEventQueue(maxsize, drop_namespace="queues", drop_reason="turn_progress_dropped_oldest")


@pytest.mark.asyncio
async def test_progress_messages_drop_oldest_and_keep_the_newest():
    queue = _queue(2)
    for n in range(3):
        await turn_control.emit_turn_message_async(queue, {"type": "thought", "content": str(n)})

    assert [queue.get_nowait()["content"] for _ in range(2)] == ["1", "2"]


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
async def test_a_final_error_is_admitted_past_a_full_queue_without_blocking():
    queue = _queue(1)
    await turn_control.emit_turn_message_async(queue, {"type": "response", "content": "a"})
    final = {"type": "error", "content": "boom", "metadata": {turn_control.TURN_FINAL_KEY: True}}

    await asyncio.wait_for(turn_control.emit_turn_message_async(queue, final), 0.5)

    assert [(await queue.get())["type"], (await queue.get())["type"]] == ["response", "error"]


@pytest.mark.asyncio
async def test_the_graph_entry_node_failure_is_a_final_error_admitted_past_a_full_queue():
    from unittest.mock import MagicMock

    from chat_workflow.graph import initialize_session

    queue = _queue(1)
    await turn_control.emit_turn_message_async(queue, {"type": "response", "content": "a"})
    config = {
        "configurable": {
            "manager": MagicMock(),
            "stream_callback": lambda data: turn_control.emit_turn_message_async(queue, data),
        }
    }

    await asyncio.wait_for(initialize_session({}, config), 0.5)  # an empty state: the guard's final error

    assert queue.qsize() == 2 and queue.waiting_putters == 0
    assert [(await queue.get())["type"], (await queue.get())["type"]] == ["response", "error"]


@pytest.mark.asyncio
async def test_a_non_final_error_waits_for_room_like_content():
    queue = _queue(1)
    await turn_control.emit_turn_message_async(queue, {"type": "response", "content": "a"})

    blocked = asyncio.create_task(turn_control.emit_turn_message_async(queue, {"type": "error", "content": "tool"}))
    await eventually(lambda: queue.waiting_putters, watch=blocked)  # a repeatable tool error is bounded
    assert not blocked.done()
    assert (await queue.get())["content"] == "a"
    await asyncio.wait_for(blocked, 0.5)
    assert queue.qsize() == 1


class _RecordingQueue(BoundedEventQueue):
    """A turn queue that remembers the deepest its content and progress ever got.

    Terminal items (the end sentinel, a final error or cancel) are admitted past the bound by design, at most one or
    two per turn, so they are not part of the depth the bound promises.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.deepest = 0
        self._admitting_terminal = False

    def put_terminal(self, item):
        self._admitting_terminal = True
        try:
            super().put_terminal(item)
        finally:
            self._admitting_terminal = False

    def _append(self, droppable, item):
        super()._append(droppable, item)
        if not self._admitting_terminal:
            self.deepest = max(self.deepest, self.qsize())


class _ChattyGraph:
    """A graph whose node streams *total* content messages through the config's ``stream_callback``."""

    def __init__(self, total: int):
        self.total = total

    async def ainvoke(self, _input, config):
        for n in range(self.total):
            await config["configurable"]["stream_callback"]({"type": "response", "content": str(n)})
        return {}


@pytest.fixture
def slow_turn(monkeypatch):
    monkeypatch.setattr(turn_cancel_bus, "get_async_redis_client", AsyncMock(return_value=FakeRedis()))
    monkeypatch.setattr(turn_control, "TURN_QUEUE_MAX", 3)
    built: list[_RecordingQueue] = []

    def _build(*args, **kwargs):
        built.append(_RecordingQueue(*args, **kwargs))
        return built[-1]

    monkeypatch.setattr(turn_control, "BoundedEventQueue", _build)
    return built


def _deepest(built):
    """The deepest any turn queue built during the test got (each queue records its own)."""
    return max((queue.deepest for queue in built), default=0)


@pytest.mark.asyncio
async def test_graph_content_waits_for_room_so_a_slow_consumer_never_grows_the_queue_past_its_bound(slow_turn):
    total, received = 40, []
    stream = turn_control.stream_graph_turn(object(), _ChattyGraph(total), "s-23269", "resume")
    async for message in stream:
        received.append(message.content)
        await asyncio.sleep(0)  # the consumer is slower than the producer, which never yields on its own

    assert _deepest(slow_turn) <= 3  # AC1: the bound holds for graph content
    assert received == [str(n) for n in range(total)]  # AC2: nothing dropped, order kept


@pytest.mark.asyncio
async def test_a_graph_producer_parks_while_the_consumer_is_stalled_and_resumes_when_it_reads(slow_turn):
    stream = turn_control.stream_graph_turn(object(), _ChattyGraph(10), "s-23269-park", "resume")
    first = await stream.__anext__()  # the turn is started and the producer runs ahead until the queue is full
    await eventually(lambda: _deepest(slow_turn) >= 3)
    await asyncio.sleep(0)  # give a producer that would overrun the bound the chance to do it
    assert _deepest(slow_turn) == 3  # parked at the bound, not admitted past it

    rest = [m.content async for m in stream]
    assert [first.content, *rest] == [str(n) for n in range(10)]


@pytest.mark.asyncio
async def test_graph_progress_still_drops_the_oldest_when_the_consumer_is_stalled(slow_turn):
    class _ThoughtGraph:
        async def ainvoke(self, _input, config):
            for n in range(10):
                await config["configurable"]["stream_callback"]({"type": "thought", "content": str(n)})
            return {}

    # Deterministic: the progress branch is put_droppable, which never awaits, so the consumer cannot read in between.
    got = [m.content async for m in turn_control.stream_graph_turn(object(), _ThoughtGraph(), "s-23269-p", "resume")]

    assert got == ["7", "8", "9"]  # progress is the droppable class: the bound held and the newest were kept


@pytest.mark.asyncio
async def test_no_content_admitted_past_the_bound_warning_is_written_for_graph_content(slow_turn, caplog):
    with caplog.at_level(logging.WARNING):
        got = [m async for m in turn_control.stream_graph_turn(object(), _ChattyGraph(20), "s-23269-w", "resume")]

    assert len(got) == 20
    assert "admitting non-droppable items past it" not in caplog.text
    assert not hasattr(turn_control, "emit_turn_message")  # the synchronous, over-bound entry point is gone


@pytest.mark.asyncio
async def test_the_turn_queue_never_calls_the_warning_over_bound_path(slow_turn, monkeypatch):
    calls = []
    monkeypatch.setattr(_RecordingQueue, "put_overbound", lambda self, item: calls.append(item), raising=False)
    got = [m async for m in turn_control.stream_graph_turn(object(), _ChattyGraph(10), "s-23269-o", "resume")]

    assert len(got) == 10
    assert calls == []  # content waits, terminal items use put_terminal: nothing reaches put_overbound


@pytest.mark.asyncio
async def test_the_closing_proof_message_is_admitted_so_persisting_is_never_interrupted():
    from chat_workflow.answer_sources import proof_message

    queue = await _full_queue()
    proof = proof_message({"id": "m", "text": "a", "metadata": {"citations": []}})  # both paths send this one

    await asyncio.wait_for(turn_control.emit_turn_message_async(queue, proof), 0.5)

    assert queue.qsize() == 2 and proof.metadata["message_id"] == "m"


async def _full_queue() -> BoundedEventQueue:
    queue = _queue(1)
    await turn_control.emit_turn_message_async(queue, {"type": "response", "content": "a"})
    return queue


async def _service_error():
    from chat_workflow.manager import ChatWorkflowManager

    return ChatWorkflowManager._create_llm_service_error(SimpleNamespace(), 503)


async def _budget_refusal():
    from chat_workflow import budget_refusal
    from services.chat_budget_gate import ChatBudgetExceeded

    refused = ChatBudgetExceeded(SimpleNamespace(period="daily", scope="user", threshold_usd=1.0), 2.0)
    with patch.object(budget_refusal, "enforce_chat_budget", AsyncMock(side_effect=refused)):
        return await budget_refusal.budget_refusal_message()


async def _invalid_call_stop():
    from chat_workflow import invalid_call_abort

    ctx = SimpleNamespace(session_id="s", consecutive_invalid_tool_calls=9, workflow_messages=[])
    with patch.object(invalid_call_abort, "audit_log", AsyncMock(return_value=True)):
        return await invalid_call_abort.abort_message(ctx, 1)


async def _repeated_call_stop():
    from chat_workflow.tool_call_loop import _append_loop_abort_message

    messages: list = []
    await _append_loop_abort_message(messages, None, 1)
    return messages[0]


async def _no_answer_on_the_older_path():
    from chat_workflow.manager import ChatWorkflowManager

    return ChatWorkflowManager._parse_exhausted_fallback(SimpleNamespace(workflow_messages=[]), "", 1)


async def _no_answer_in_the_graph():
    from chat_workflow.graph_parse_feedback import _fallback

    update = await _fallback({}, {"all_llm_responses": [""], "workflow_messages": []}, None)
    return update["workflow_messages"][0]


async def _no_answer_in_the_final_pass():
    from chat_workflow.final_pass import _with_fallback

    return _with_fallback([], "", None, 1)[0][0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "build",
    [
        _service_error,
        _budget_refusal,
        _invalid_call_stop,
        _repeated_call_stop,
        _no_answer_on_the_older_path,
        _no_answer_in_the_graph,
        _no_answer_in_the_final_pass,
    ],
    ids=lambda build: build.__name__.strip("_"),
)
async def test_every_message_that_says_why_the_turn_ends_is_admitted_past_a_full_queue(build):
    """Waiting for room there would let the deadline put the timeout text in place of the real reason."""
    queue = await _full_queue()
    message = await build()

    await asyncio.wait_for(turn_control.emit_turn_message_async(queue, message), 0.5)

    assert queue.qsize() == 2 and queue.waiting_putters == 0


@pytest.mark.asyncio
async def test_the_approval_card_that_ends_a_turn_does_not_wait_for_room(slow_turn):
    class _PausingGraph:
        async def ainvoke(self, _input, config):
            for n in range(4):  # one is read, three fill the queue
                await config["configurable"]["stream_callback"]({"type": "response", "content": str(n)})
            return {"__interrupt__": [SimpleNamespace(value={"type": "approval_required", "content": "card"})]}

    stream = turn_control.stream_graph_turn(object(), _PausingGraph(), "s-23269-card", "resume")
    first = await stream.__anext__()
    (turn,) = turn_control._REGISTRY.turns["s-23269-card"]
    await eventually(turn.task.done)  # the turn ends although nobody reads on

    assert [first.content, *[m.content async for m in stream]] == ["0", "1", "2", "3", "card"]


@pytest.mark.asyncio
async def test_a_failed_model_pass_and_a_refused_turn_are_awaited_and_admitted_past_a_full_queue():
    from chat_workflow.graph_hooks import fail_model_pass, refused_turn
    from services.llm_default_route import ProviderTurnRefused

    queue = _queue(1)
    await turn_control.emit_turn_message_async(queue, {"type": "response", "content": "a"})
    send = partial(turn_control.emit_turn_message_async, queue)
    refusal = ProviderTurnRefused("refused")

    await asyncio.wait_for(fail_model_pass(refusal, [], send, ("step", 0.0), "s", 1), 0.5)
    await asyncio.wait_for(refused_turn(refusal, send), 0.5)

    assert queue.qsize() == 3 and queue.waiting_putters == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["consumer-gone", "deadline"])
async def test_a_producer_waiting_for_room_is_released_when_the_turn_ends(slow_turn, monkeypatch, ending):
    monkeypatch.setattr("chat_workflow.graph.delete_thread_checkpoints", AsyncMock())  # no Redis here
    if ending == "deadline":
        monkeypatch.setattr(turn_control, "CHAT_TURN_TIMEOUT_SECONDS", 0.5)
    stream = turn_control.stream_graph_turn(object(), _ChattyGraph(10), f"s-23269-{ending}", "resume")
    await stream.__anext__()
    await eventually(lambda: slow_turn[0].waiting_putters)

    if ending == "deadline":  # the consumer stays stalled past the deadline, then reads what was queued
        await eventually(lambda: not slow_turn[0].waiting_putters)
        assert [m.content async for m in stream][-1] == turn_control.TIMEOUT_MESSAGE
    else:
        await asyncio.wait_for(stream.aclose(), 0.5)

    assert slow_turn[0].waiting_putters == 0
