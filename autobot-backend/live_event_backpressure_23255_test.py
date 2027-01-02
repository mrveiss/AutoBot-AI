# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stalled live-event client cannot delay other clients or the publisher (#23255)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.websockets import WebSocketState

import events.client_sender as client_sender
from autobot_shared.eventually import eventually
from live_event_manager import LiveEventManager


def _dropped(reason: str) -> float:
    from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

    labels = {"namespace": "live_events", "reason": reason}
    return get_metrics_manager().registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0


def _ws(send_json=None):
    ws = MagicMock()
    ws.client_state = WebSocketState.CONNECTED
    ws.send_json = send_json or AsyncMock()
    ws.close = AsyncMock()
    return ws


async def _never_returns(_message):
    await asyncio.Event().wait()


async def _until(predicate, timeout=2.0):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout)


@pytest.fixture
def manager():
    mgr = LiveEventManager()
    stream = MagicMock()
    stream.next_event_id = AsyncMock(side_effect=range(1, 1000))
    stream.append = AsyncMock()
    mgr.stream = stream
    with patch("live_event_manager.get_channel_event_stream", return_value=stream):
        yield mgr


@pytest.mark.asyncio
async def test_never_reading_client_does_not_block_publish_or_other_clients(manager):
    stalled, healthy = _ws(_never_returns), _ws()
    for ws in (stalled, healthy):
        await manager.subscribe(ws, "global")

    sent = await asyncio.wait_for(manager.publish("global", "e", {"n": 1}), 0.5)

    assert sent == 2
    await _until(lambda: healthy.send_json.await_count == 1)
    await manager.shutdown()


@pytest.mark.asyncio
async def test_messages_arrive_in_publish_order_per_client(manager):
    ws = _ws()
    await manager.subscribe(ws, "global")
    for n in range(5):
        await manager.publish("global", "e", {"n": n})

    await _until(lambda: ws.send_json.await_count == 5)
    assert [c.args[0]["payload"]["n"] for c in ws.send_json.await_args_list] == [0, 1, 2, 3, 4]
    await manager.shutdown()


@pytest.mark.asyncio
async def test_queue_overflow_drops_and_closes_the_client_with_a_metric(manager):
    stalled, healthy = _ws(_never_returns), _ws()
    for ws in (stalled, healthy):
        await manager.subscribe(ws, "global")
    before = _dropped("client_queue_full")

    with patch.object(client_sender, "CLIENT_QUEUE_MAX", 1):
        manager._senders.clear()
        for ws in (stalled, healthy):
            manager._ensure_sender(ws)
        await asyncio.wait_for(manager.publish("global", "e", {"n": 0}), 0.5)
        await eventually(manager._senders[id(stalled)]._queue.empty)  # the writer took it and is stuck sending
        await _until(lambda: healthy.send_json.await_count == 1)
        for n in (1, 2):
            await asyncio.wait_for(manager.publish("global", "e", {"n": n}), 0.5)
            # AsyncMock awaits never yield, so without this the healthy client's one-slot queue also
            # overflows (a second, correct, drop and metric) before its writer runs: only the stalled one may.
            await _until(lambda: healthy.send_json.await_count == n + 1)

    await _until(lambda: stalled.close.await_count == 1)
    assert stalled.close.await_args.kwargs == {"code": 1013}  # retryable: the client reconnects
    assert _dropped("client_queue_full") == before + 1
    assert id(stalled) not in manager._senders
    assert id(healthy) in manager._senders
    await manager.shutdown()


@pytest.mark.asyncio
async def test_send_timeout_drops_and_closes_the_client_with_a_metric(manager):
    stalled = _ws(_never_returns)
    await manager.subscribe(stalled, "global")
    before = _dropped("client_send_timeout")

    with (
        patch.object(client_sender, "CLIENT_SEND_TIMEOUT_S", 0.05),
        patch("live_event_manager.CLIENT_SEND_TIMEOUT_S", 0.05),
    ):
        await manager.publish("global", "e", {})
        await _until(lambda: stalled.close.await_count == 1)

    assert _dropped("client_send_timeout") == before + 1
    assert id(stalled) not in manager._senders


@pytest.mark.asyncio
async def test_remove_client_cancels_the_writer_task(manager):
    ws = _ws(_never_returns)
    await manager.subscribe(ws, "global")
    await manager.publish("global", "e", {})
    sender = manager._senders[id(ws)]
    task = sender._task

    await manager.remove_client(ws)

    assert task.done()
    assert sender.closed


@pytest.mark.asyncio
async def test_durable_publish_still_appends_to_the_replay_window(manager):
    ws = _ws()
    await manager.subscribe(ws, "task:t1")

    await manager.publish("task:t1", "e", {"k": "v"}, durable=True)

    await _until(lambda: ws.send_json.await_count == 1)
    stream = manager.stream
    stream.append.assert_awaited_once()
    assert ws.send_json.await_args.args[0]["event_id"] == stream.append.await_args.args[1]["event_id"]
    await manager.shutdown()


@pytest.mark.asyncio
async def test_shutdown_delivers_queued_messages_before_cancelling_the_writers(manager):
    async def slow_send(_message):
        await asyncio.sleep(0.01)

    ws = _ws(AsyncMock(side_effect=slow_send))
    await manager.subscribe(ws, "global")
    for n in range(5):
        await manager.publish("global", "e", {"n": n})

    await manager.shutdown()

    assert ws.send_json.await_count == 5, "messages queued before shutdown must be delivered, not cancelled"
    assert manager._senders == {}


@pytest.mark.asyncio
async def test_a_burst_of_publishes_after_overflow_closes_the_socket_once(manager):
    stalled = _ws(_never_returns)
    await manager.subscribe(stalled, "global")

    with patch.object(client_sender, "CLIENT_QUEUE_MAX", 1):
        manager._senders.clear()
        manager._ensure_sender(stalled)
        await manager.publish("global", "e", {"n": 0})
        await eventually(manager._senders[id(stalled)]._queue.empty)  # the writer took it and is stuck sending
        for n in range(1, 6):
            await manager.publish("global", "e", {"n": n})

    await _until(lambda: stalled.close.await_count >= 1 and id(stalled) not in manager._senders)
    assert stalled.close.await_count == 1


@pytest.mark.asyncio
async def test_a_failing_on_drop_is_logged_and_does_not_escape_the_writer():
    async def failing_send(_message):
        raise RuntimeError("socket closed")

    async def failing_on_drop(_sender, _reason):
        raise ValueError("removal failed")

    sender = client_sender.ClientSender(
        failing_send, namespace="live_events", failure_reason="client_send_failed", on_drop=failing_on_drop
    )
    sender.enqueue({"m": 1})

    await _until(lambda: sender._task.done())
    assert sender._task.exception() is None
    assert sender.closed


@pytest.mark.asyncio
async def test_drain_returns_at_once_when_the_writer_task_died_without_closing():
    sender = client_sender.ClientSender(AsyncMock(), namespace="live_events", failure_reason="x", on_drop=AsyncMock())
    sender.enqueue({"m": 1})
    sender._task.cancel()
    await asyncio.gather(sender._task, return_exceptions=True)
    sender._closed = False  # the writer died but the sender was never marked closed

    await asyncio.wait_for(sender.drain(), 0.5)  # far below CLIENT_SEND_TIMEOUT_S


@pytest.mark.asyncio
async def test_subscribe_from_a_closed_socket_creates_no_sender(manager):
    ws = _ws()
    ws.client_state = WebSocketState.DISCONNECTED

    assert await manager.subscribe(ws, "global") is False
    assert manager._senders == {}


@pytest.mark.asyncio
async def test_drain_waits_for_a_message_in_flight_to_finish_sending():
    release, delivered, order = asyncio.Event(), [], []

    async def slow_send(message):
        await release.wait()
        await asyncio.sleep(0)  # a yield after release: a drain that returned early would log first
        delivered.append(message)
        order.append("sent")

    sender = client_sender.ClientSender(slow_send, namespace="live_events", failure_reason="x", on_drop=AsyncMock())
    sender.enqueue({"m": 1})
    await eventually(sender._queue.empty)  # the writer has taken the message and is mid-send

    async def drain_and_log():
        await sender.drain()
        order.append("drained")

    draining = asyncio.ensure_future(drain_and_log())
    release.set()
    await asyncio.wait_for(draining, 0.5)
    assert order == ["sent", "drained"]
    assert delivered == [{"m": 1}]
    await sender.aclose()


@pytest.mark.asyncio
async def test_a_message_enqueued_during_a_drain_is_delivered_before_drain_returns():
    release, started, delivered, order = asyncio.Event(), asyncio.Event(), [], []

    async def gated_send(message):
        started.set()
        await release.wait()
        delivered.append(message)
        order.append(f"sent{message['m']}")

    sender = client_sender.ClientSender(gated_send, namespace="live_events", failure_reason="x", on_drop=AsyncMock())

    async def drain_and_log():
        await sender.drain()
        order.append("drained")

    sender.enqueue({"m": 1})
    draining = asyncio.ensure_future(drain_and_log())
    await asyncio.wait_for(started.wait(), 0.5)  # m1 is mid-send and the drain has begun waiting on it
    sender.enqueue({"m": 2})
    release.set()

    await asyncio.wait_for(draining, 0.5)
    assert delivered == [{"m": 1}, {"m": 2}]
    assert order == ["sent1", "sent2", "drained"]
    await sender.aclose()


@pytest.mark.asyncio
async def test_a_message_enqueued_after_the_idle_waiter_completes_is_still_drained():
    delivered, order = [], []

    async def send(message):
        delivered.append(message)
        order.append(f"sent{message['m']}")

    sender = client_sender.ClientSender(send, namespace="live_events", failure_reason="x", on_drop=AsyncMock())
    real_set = sender._idle.set

    def set_then_enqueue():
        real_set()  # the drain's idle waiter is now resolved but has not resumed yet
        sender._idle.set = real_set
        sender.enqueue({"m": 2})  # a new message clears the flag before the drain looks again

    sender._idle.set = set_then_enqueue
    sender.enqueue({"m": 1})
    await asyncio.wait_for(sender.drain(), 0.5)
    order.append("drained")

    assert delivered == [{"m": 1}, {"m": 2}]
    assert order == ["sent1", "sent2", "drained"]
    await sender.aclose()


@pytest.mark.asyncio
async def test_abandoning_a_command_stream_cancels_and_awaits_its_producer():
    from intelligence import stream_queue
    from intelligence.streaming_executor import StreamingCommandExecutor

    producer_stopped = []
    queue_filled = asyncio.Event()

    async def endless(*_args, **_kwargs):
        sent = 0
        try:
            while True:
                if sent == 2:  # the 1st chunk was read, the 2nd fills the one slot, the 3rd parks at put
                    queue_filled.set()
                yield "chunk"
                sent += 1
        finally:
            producer_stopped.append(True)

    process = MagicMock()
    process.wait = AsyncMock(return_value=0)
    executor = StreamingCommandExecutor(MagicMock(), MagicMock())
    with (
        patch.object(stream_queue, "CHUNK_QUEUE_MAX", 1),
        patch.object(executor, "_stream_process_output", endless),
    ):
        stream = executor._execute_and_stream_output(process, "p", "cmd", "goal", 30, False, 0.0)
        await stream.__anext__()
        await asyncio.wait_for(queue_filled.wait(), timeout=5)  # the producer is now pushing against the bound
        await stream.aclose()

    assert producer_stopped == [True]  # cancelled and awaited before aclose returned


def test_cancelling_a_started_sender_without_a_running_loop_is_safe():
    loop = asyncio.new_event_loop()
    try:
        holder = {}

        async def start():
            sender = client_sender.ClientSender(
                _never_returns, namespace="live_events", failure_reason="x", on_drop=AsyncMock()
            )
            sender.enqueue({"m": 1})
            await asyncio.sleep(0)
            holder["sender"] = sender

        loop.run_until_complete(start())
        sender = holder["sender"]
        sender.cancel()  # no running loop here: current_task() must not be consulted

        loop.run_until_complete(asyncio.sleep(0.01))
        assert sender.closed and sender._task.cancelled()
    finally:
        loop.close()


@pytest.mark.asyncio
async def test_a_failed_broadcast_send_drops_and_closes_the_client():
    from api import websockets as ws_api

    ws = _ws(AsyncMock(side_effect=RuntimeError("websocket is closed")))
    handler = await ws_api._create_broadcast_event_handler(ws, None, "user", None)
    dropped = []

    async def on_drop(_sender, reason):
        dropped.append(reason)

    sender = client_sender.ClientSender(handler, namespace="live_events", failure_reason="cb_failed", on_drop=on_drop)
    with patch.object(ws_api, "_event_is_for_user", AsyncMock(return_value=True)):
        sender.enqueue({"type": "e"})
        await _until(lambda: bool(dropped))

    assert dropped == ["cb_failed"]
    await sender.aclose()


@pytest.mark.asyncio
async def test_closing_the_fan_out_finishes_each_model_stream_before_it_returns():
    from api import chat_compare
    from autobot_shared.bounded_queue import BoundedEventQueue

    order, produced = [], {"n": 0}
    real_put_overbound = BoundedEventQueue.put_overbound

    def recording_put_overbound(self, item):
        order.append("sentinel" if item is None else "item")
        real_put_overbound(self, item)

    async def endless(_spec, _messages, _user_id=None):
        try:
            while True:
                produced["n"] += 1
                yield "x"
        finally:
            order.append("stream_finally")  # stands in for the spend record in recorded_stream's finally

    with (
        patch.object(chat_compare, "COMPARE_QUEUE_MAX", 1),
        patch.object(chat_compare, "_stream_single_model", endless),
        patch.object(BoundedEventQueue, "put_overbound", recording_put_overbound),
    ):
        fan_out = chat_compare._fan_out_stream(["a"], [])
        await fan_out.__anext__()
        await _until(lambda: produced["n"] >= 3)  # one consumed, one queued, the third parked in queue.put
        await fan_out.aclose()

    assert order == ["stream_finally", "sentinel"]  # finished first, then the done sentinel; not left to the finaliser


def _loop_in_a_thread():
    import threading

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    return loop, thread


def _start_sender_on(loop):
    async def start():
        sender = client_sender.ClientSender(
            _never_returns, namespace="live_events", failure_reason="x", on_drop=AsyncMock()
        )
        sender.enqueue({"m": 1})
        await asyncio.sleep(0)
        return sender

    return asyncio.run_coroutine_threadsafe(start(), loop).result(2.0)


def test_cancelling_a_sender_whose_loop_runs_in_another_thread_cancels_its_writer():
    import time

    loop, thread = _loop_in_a_thread()
    try:
        sender = _start_sender_on(loop)
        sender.cancel()  # from this thread, while the writer's loop is running elsewhere

        deadline = time.monotonic() + 2.0
        while not sender._task.cancelled() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert sender._task.cancelled()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2.0)
        loop.close()


def test_cancelling_a_sender_whose_loop_has_closed_does_not_raise():
    loop, thread = _loop_in_a_thread()
    try:
        sender = _start_sender_on(loop)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2.0)
        loop.close()

    sender.cancel()  # the loop is gone between the check and the call: treated as already stopped

    assert sender.closed


@pytest.mark.asyncio
async def test_closing_the_fan_out_awaits_the_nested_recording_stream_cleanup():
    from api import chat_compare

    recorded = []
    produced = {"n": 0}

    async def recording_stream(_provider, _request):  # the inner layer: spend is recorded in its finally
        try:
            while True:
                produced["n"] += 1
                yield "chunk"
        finally:
            await asyncio.sleep(0.02)  # gated: only an awaited close can see this finish
            recorded.append(True)

    registry = MagicMock()
    registry.get_provider_for_request = AsyncMock(return_value=object())
    with (
        patch.object(chat_compare, "COMPARE_QUEUE_MAX", 1),
        patch.object(chat_compare, "recorded_stream", recording_stream),
        patch.object(chat_compare, "_build_compare_request", return_value=object()),
        patch("llm_shared.get_provider_registry", return_value=registry),
    ):
        # a provider's name before the "/", so the spec names a provider and no default route is looked up (#23844)
        fan_out = chat_compare._fan_out_stream(["ollama/m"], [{"role": "user", "content": "hi"}])
        await fan_out.__anext__()
        await _until(lambda: produced["n"] >= 3)  # one consumed, one queued at the bound, the third parks the drain
        await fan_out.aclose()

    assert recorded == [True]


@pytest.mark.asyncio
async def test_pump_awaits_source_cleanup_and_always_admits_the_sentinel():
    from autobot_shared.bounded_queue import BoundedEventQueue
    from intelligence.stream_queue import cancel_and_reap, pump_chunks

    cleaned = []

    async def source():
        try:
            while True:
                yield "x"
        finally:
            await asyncio.sleep(0.02)
            cleaned.append(True)

    queue, sentinel = BoundedEventQueue(1), object()
    pump = asyncio.ensure_future(pump_chunks(source(), queue, sentinel))
    await _until(lambda: queue.waiting_putters)  # parked at the bound
    await cancel_and_reap(pump)

    assert cleaned == [True]  # finished before the pump did, not left to the finaliser
    assert [queue.get_nowait(), queue.get_nowait()] == ["x", sentinel]


@pytest.mark.asyncio
async def test_pump_admits_the_sentinel_even_when_closing_the_source_fails():
    from autobot_shared.bounded_queue import BoundedEventQueue
    from intelligence.stream_queue import pump_chunks

    class BadSource:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

        async def aclose(self):
            raise RuntimeError("close failed")

    queue, sentinel = BoundedEventQueue(1), object()
    with pytest.raises(RuntimeError, match="close failed"):
        await pump_chunks(BadSource(), queue, sentinel)

    assert queue.get_nowait() is sentinel


@pytest.mark.asyncio
async def test_collect_chunks_closes_the_reader_when_it_hits_the_batch_limit():
    from intelligence.streaming_executor import StreamingCommandExecutor

    closed = []

    async def reader():
        try:
            while True:
                yield "line"
        finally:
            await asyncio.sleep(0.01)
            closed.append(True)

    executor = StreamingCommandExecutor(MagicMock(), MagicMock())
    chunks = await executor._collect_chunks(reader())

    assert len(chunks) == 10 and closed == [True]
