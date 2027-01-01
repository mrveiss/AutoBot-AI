# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the voice_stream WebSocket streaming path (#12501).

Exercises ``_stream_chunks_pipelined`` (shared by ``speak`` and
``speak_sentence``) and ``_tts_queue_worker`` directly against a fake
WebSocket and a fake TTSClient.synthesize_stream, so no real worker/network
is required. Covers: multi-chunk forwarding, tts_start/tts_end framing,
barge-in (cancel_event) stopping mid-stream, and error propagation.
"""

import asyncio
import base64
import contextlib
import io
import wave
from unittest.mock import patch

import pytest
from starlette.websockets import WebSocketState

from api.voice_stream import _stream_chunks_pipelined, _tts_queue_worker
from autobot_shared.eventually import eventually


class _FakeWebSocket:
    """Minimal WebSocket stand-in recording every JSON message sent."""

    def __init__(self) -> None:
        self.client_state = WebSocketState.CONNECTED
        self.sent: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.sent.append(data)


class _FakeTTSClient:
    """Stand-in for TTSClient exposing the chunk-stream entry points (#12501).

    ``stream_or_synthesize`` is what ``voice_stream`` calls since #13215/#12886
    (it degrades to the whole-utterance route on a stale worker); it shares the
    same generator here because these tests are about the WS framing, not the
    worker-capability fallback -- that is covered in ``voice_latency_test``.
    """

    def __init__(self, chunks, cancel_event=None, cancel_after=None, closed_flag=None) -> None:
        self._chunks = chunks
        self._cancel_event = cancel_event
        self._cancel_after = cancel_after
        self._closed_flag = closed_flag

    def synthesize_stream(self, text: str, voice_id: str = "", language: str = ""):
        return self._gen()

    def stream_or_synthesize(self, text: str, voice_id: str = "", language: str = ""):
        return self._gen()

    async def _gen(self):
        try:
            for i, chunk in enumerate(self._chunks):
                yield chunk
                if self._cancel_event is not None and self._cancel_after is not None and i + 1 == self._cancel_after:
                    self._cancel_event.set()
        finally:
            if self._closed_flag is not None:
                self._closed_flag["closed"] = True


class TestStreamChunksPipelined:
    @pytest.mark.asyncio
    async def test_forwards_each_chunk_and_sends_tts_end(self):
        ws = _FakeWebSocket()
        chunks = [b"wav-1", b"wav-2", b"wav-3"]
        fake_client = _FakeTTSClient(chunks)

        with patch("api.voice_stream.get_tts_client", return_value=fake_client):
            await _stream_chunks_pipelined(ws, "hello world", asyncio.Event())

        types = [m["type"] for m in ws.sent]
        assert types == ["tts_start", "tts_audio", "tts_audio", "tts_audio", "tts_end"]

        audio_msgs = [m for m in ws.sent if m["type"] == "tts_audio"]
        assert [m["chunk"] for m in audio_msgs] == [1, 2, 3]
        assert base64.b64decode(audio_msgs[0]["data"]) == b"wav-1"
        assert base64.b64decode(audio_msgs[2]["data"]) == b"wav-3"

    @pytest.mark.asyncio
    async def test_empty_text_sends_start_and_end_only_no_worker_call(self):
        ws = _FakeWebSocket()

        with patch("api.voice_stream.get_tts_client") as mock_get_client:
            await _stream_chunks_pipelined(ws, "", asyncio.Event())

        assert [m["type"] for m in ws.sent] == ["tts_start", "tts_end"]
        mock_get_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_barge_in_cancel_event_stops_mid_stream_and_closes_generator(self):
        """cancel_event set mid-stream stops forwarding further chunks and
        aclosing() tears down the worker's HTTP stream (#1527, #12501)."""
        ws = _FakeWebSocket()
        cancel_event = asyncio.Event()
        chunks = [b"wav-1", b"wav-2", b"wav-3", b"wav-4"]
        closed_flag = {"closed": False}
        fake_client = _FakeTTSClient(chunks, cancel_event=cancel_event, cancel_after=2, closed_flag=closed_flag)

        with patch("api.voice_stream.get_tts_client", return_value=fake_client):
            await _stream_chunks_pipelined(ws, "hello world", cancel_event)

        audio_msgs = [m for m in ws.sent if m["type"] == "tts_audio"]
        assert len(audio_msgs) == 2  # chunks 3 and 4 never sent
        assert ws.sent[-1]["type"] == "tts_end"
        assert closed_flag["closed"] is True

    @pytest.mark.asyncio
    async def test_synthesis_error_sends_error_and_still_sends_tts_end(self):
        class _FailingClient:
            def stream_or_synthesize(self, text, voice_id="", language=""):
                async def _gen():
                    yield b"wav-1"
                    raise RuntimeError("worker exploded")

                return _gen()

        ws = _FakeWebSocket()
        with patch("api.voice_stream.get_tts_client", return_value=_FailingClient()):
            await _stream_chunks_pipelined(ws, "hello", asyncio.Event())

        types = [m["type"] for m in ws.sent]
        assert types == ["tts_start", "tts_audio", "error", "tts_end"]
        failed = ws.sent[2]
        assert "worker exploded" not in str(failed)
        assert (failed["code"], failed["text"], failed["audio_sent"]) == ("voice.speech_unavailable", "hello", True)

    @pytest.mark.asyncio
    async def test_a_failure_before_any_audio_says_none_was_sent(self):
        class _DeadClient:
            def stream_or_synthesize(self, text, voice_id="", language=""):
                async def _gen():
                    raise ConnectionError("refused")
                    yield b""

                return _gen()

        ws = _FakeWebSocket()
        with patch("api.voice_stream.get_tts_client", return_value=_DeadClient()):
            await _stream_chunks_pipelined(ws, "hello", asyncio.Event())

        assert [m["type"] for m in ws.sent] == ["tts_start", "error", "tts_end"]
        assert ws.sent[1]["audio_sent"] is False


class TestStreamedWavIsMarked:
    @pytest.mark.asyncio
    async def test_each_websocket_wav_carries_the_marker_inside(self):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(24_000)
            out.writeframes(b"\x01\x00" * 240)
        ws = _FakeWebSocket()

        with patch("api.voice_stream.get_tts_client", return_value=_FakeTTSClient([buffer.getvalue()])):
            await _stream_chunks_pipelined(ws, "hello", asyncio.Event())

        sent = base64.b64decode(ws.sent[1]["data"])
        assert b"X-Synthetic-Audio: ai-generated" in sent
        with wave.open(io.BytesIO(sent), "rb") as wav:
            assert (wav.getnframes(), wav.getframerate(), wav.readframes(240)) == (240, 24_000, b"\x01\x00" * 240)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("chunks", [[], [b""]], ids=["no-chunk", "empty-chunk"])
    async def test_a_stream_with_no_audio_says_none_was_sent(self, chunks):
        ws = _FakeWebSocket()

        with patch("api.voice_stream.get_tts_client", return_value=_FakeTTSClient(chunks)):
            await _stream_chunks_pipelined(ws, "hello", asyncio.Event())

        assert [m["type"] for m in ws.sent] == ["tts_start", "error", "tts_end"]
        assert (ws.sent[1]["text"], ws.sent[1]["audio_sent"]) == ("hello", False)


class TestTtsQueueWorker:
    @pytest.mark.asyncio
    async def test_speak_sentence_forwards_chunks_and_tts_end(self):
        ws = _FakeWebSocket()
        chunks = [b"wav-1", b"wav-2"]
        fake_client = _FakeTTSClient(chunks)
        cancel_event = asyncio.Event()
        queue: asyncio.Queue = asyncio.Queue()
        await queue.put(("hello", "alba", "en"))

        with patch("api.voice_stream.get_tts_client", return_value=fake_client):
            worker_task = asyncio.create_task(_tts_queue_worker(ws, queue, cancel_event))
            await eventually(lambda: any(m["type"] == "tts_end" for m in ws.sent), watch=worker_task)
            worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker_task

        assert [m["type"] for m in ws.sent] == ["tts_start", "tts_audio", "tts_audio", "tts_end"]


class TestSentenceQueueBound:
    @pytest.mark.asyncio
    async def test_a_full_sentence_queue_blocks_content_and_never_the_flush_sentinel(self):
        from autobot_shared.bounded_queue import BoundedEventQueue

        queue = BoundedEventQueue(1)
        await queue.put(("one", "v", "en"))
        blocked = asyncio.ensure_future(queue.put(("two", "v", "en")))
        await eventually(lambda: queue.waiting_putters, watch=blocked)  # the producer is parked waiting for room
        assert not blocked.done()  # content waits, is not dropped

        queue.put_terminal(None)  # the terminal sentinel never blocks (the flush itself is covered below)
        assert queue.get_nowait() == ("one", "v", "en")
        assert queue.waiting_putters  # the sentinel still fills the bound: the producer stays parked
        assert queue.get_nowait() is None  # consuming the sentinel frees the room
        await asyncio.wait_for(blocked, 0.5)

    @pytest.mark.asyncio
    async def test_repeated_flushes_on_a_full_stalled_queue_never_grow_it_and_a_flush_after_the_drain_works(self):
        from api.voice_stream import _queue_flush
        from autobot_shared.bounded_queue import BoundedEventQueue

        queue = BoundedEventQueue(2)
        queue.put_nowait(("one", "v", "en"))
        queue.put_nowait(("two", "v", "en"))  # full; the worker is stalled
        for _ in range(50):
            _queue_flush(queue)
        assert queue.qsize() == queue.maxsize

        queue.get_nowait()
        queue.get_nowait()
        _queue_flush(queue)
        assert queue.get_nowait() is None  # a flush once there is room still queues its sentinel

    @pytest.mark.asyncio
    async def test_a_flood_of_flushes_on_a_non_full_queue_leaves_room_for_speak_sentence(self):
        from api.voice_stream import _queue_flush
        from autobot_shared.bounded_queue import BoundedEventQueue

        queue = BoundedEventQueue(4)
        queue.put_nowait(("one", "v", "en"))
        for _ in range(50):
            _queue_flush(queue)
        assert queue.qsize() == 2  # one sentence, one pending sentinel
        queue.put_nowait(("two", "v", "en"))  # speak_sentence still has room
        _queue_flush(queue)  # a sentinel after content is a new boundary
        assert queue.qsize() == 4

    @pytest.mark.asyncio
    async def test_speak_sentence_on_a_full_queue_returns_promptly_with_an_error_frame_and_barge_in_still_works(self):
        from api.voice_stream import _handle_ws_message
        from autobot_shared.bounded_queue import BoundedEventQueue

        ws = _FakeWebSocket()
        queue = BoundedEventQueue(1)
        queue.put_nowait(("one", "v", "en"))
        states: list[str] = []

        async def set_state(state):
            states.append(state)

        ctx = {
            "cancel_tts": asyncio.Event(),
            "tts_task": None,
            "sentence_queue": queue,
            "queue_worker_task": None,
            "set_state": set_state,
            "get_state": lambda: "idle",
        }

        await asyncio.wait_for(_handle_ws_message({"type": "speak_sentence", "text": "two"}, ws, ctx), 0.5)
        assert ws.sent[-1]["type"] == "error" and ws.sent[-1]["code"] == "sentence_queue_full"
        assert queue.qsize() == 1  # nothing was dropped or replaced

        await asyncio.wait_for(_handle_ws_message({"type": "barge_in"}, ws, ctx), 0.5)
        assert queue.empty() and states[-1] == "listening"
        ctx["queue_worker_task"].cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ctx["queue_worker_task"]


class TestSentenceRejectionIsCounted:
    @staticmethod
    def _dropped() -> float:
        from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

        labels = {"namespace": "queues", "reason": "queue_full"}
        return (
            get_metrics_manager().registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0
        )

    @pytest.mark.asyncio
    async def test_a_rejected_sentence_increments_the_drop_count_and_an_admitted_one_does_not(self):
        from api.voice_stream import _queue_sentence
        from autobot_shared.bounded_queue import BoundedEventQueue

        ws, queue = _FakeWebSocket(), BoundedEventQueue(1)
        before = self._dropped()

        await _queue_sentence({"text": "one"}, ws, queue)  # room: admitted
        assert self._dropped() == before

        await _queue_sentence({"text": "two"}, ws, queue)  # full: rejected
        assert self._dropped() == before + 1
        assert ws.sent[-1]["code"] == "sentence_queue_full"


class TestSentenceIdIsEchoed:
    @pytest.mark.asyncio
    async def test_every_answer_about_a_sentence_carries_its_id(self):
        ws = _FakeWebSocket()

        with patch("api.voice_stream.get_tts_client", return_value=_FakeTTSClient([b"wav-1"])):
            await _stream_chunks_pipelined(ws, "hello", asyncio.Event(), ref={"sentence_id": "7"})
        with patch("api.voice_stream.get_tts_client", return_value=_FakeTTSClient([])):
            await _stream_chunks_pipelined(ws, "hello", asyncio.Event(), ref={"sentence_id": "8"})

        assert [(m["type"], m["sentence_id"]) for m in ws.sent] == [
            ("tts_start", "7"),
            ("tts_audio", "7"),
            ("tts_end", "7"),
            ("tts_start", "8"),
            ("error", "8"),
            ("tts_end", "8"),
        ]

    @pytest.mark.asyncio
    async def test_a_refusal_names_the_refused_sentence_and_an_unusable_id_is_not_echoed(self):
        from api.voice_stream import _queue_sentence
        from autobot_shared.bounded_queue import BoundedEventQueue

        ws, queue = _FakeWebSocket(), BoundedEventQueue(1)
        await _queue_sentence({"text": "one", "sentence_id": "1"}, ws, queue)

        await _queue_sentence({"text": "two", "sentence_id": "2"}, ws, queue)
        await _queue_sentence({"text": "three", "sentence_id": "x" * 65}, ws, queue)

        assert ws.sent[0]["sentence_id"] == "2"
        assert "sentence_id" not in ws.sent[1]


class TestSpeakReplacesSpeak:
    @pytest.mark.asyncio
    async def test_nothing_of_the_first_reply_follows_the_start_of_the_second(self):
        from api.voice_stream import _handle_ws_message

        release = asyncio.Event()

        class _HeldClient:
            def stream_or_synthesize(self, text, voice_id="", language=""):
                async def _gen():
                    yield text.encode()
                    if text == "first":
                        await release.wait()
                        yield b"late"

                return _gen()

        ws, state = _FakeWebSocket(), ["idle"]

        async def set_state(new_state):
            state[0] = new_state

        ctx = {"cancel_tts": asyncio.Event(), "tts_task": None, "set_state": set_state, "get_state": lambda: state[0]}
        with (
            patch("api.voice_stream.get_tts_client", return_value=_HeldClient()),
            patch("api.voice_stream.resolve_voice_id", return_value=""),
        ):
            first = await _handle_ws_message({"type": "speak", "text": "first", "sentence_id": "1"}, ws, ctx)
            await eventually(lambda: any(m["type"] == "tts_audio" for m in ws.sent), watch=first)
            ctx["tts_task"] = first
            second = await _handle_ws_message({"type": "speak", "text": "second", "sentence_id": "2"}, ws, ctx)
            release.set()
            await second
            await asyncio.wait({first})

        ids = [m["sentence_id"] for m in ws.sent]
        assert ids[ids.index("2") :] == ["2", "2", "2"]
        assert {"type": "tts_end", "sentence_id": "1"} in ws.sent

    @pytest.mark.asyncio
    async def test_the_watcher_of_the_replaced_reply_does_not_set_idle_over_the_new_one(self):
        from api.voice_stream import _handle_ws_message

        old_end, new_audio = asyncio.Event(), asyncio.Event()

        class _SlowEndSocket(_FakeWebSocket):
            async def send_json(self, data: dict) -> None:
                if data == {"type": "tts_end", "sentence_id": "1"}:
                    await old_end.wait()  # the old watcher is still sending while the new reply starts
                await super().send_json(data)

        class _HeldClient:
            def stream_or_synthesize(self, text, voice_id="", language=""):
                async def _gen():
                    yield text.encode()
                    await new_audio.wait()

                return _gen()

        ws, state = _SlowEndSocket(), ["idle"]

        async def set_state(new_state):
            state[0] = new_state
            await asyncio.sleep(0)  # a real one sends on the socket, and lets other tasks run

        ctx = {"cancel_tts": asyncio.Event(), "tts_task": None, "set_state": set_state, "get_state": lambda: state[0]}
        with (
            patch("api.voice_stream.get_tts_client", return_value=_HeldClient()),
            patch("api.voice_stream.resolve_voice_id", return_value=""),
        ):
            first = await _handle_ws_message({"type": "speak", "text": "first", "sentence_id": "1"}, ws, ctx)
            await eventually(lambda: any(m["type"] == "tts_audio" for m in ws.sent), watch=first)
            ctx["tts_task"] = first
            second = await _handle_ws_message({"type": "speak", "text": "second", "sentence_id": "2"}, ws, ctx)
            old_end.set()
            await eventually(lambda: {"type": "tts_end", "sentence_id": "1"} in ws.sent, watch=second)
            for _ in range(5):
                await asyncio.sleep(0)
            assert state[0] == "speaking"
            new_audio.set()
            await eventually(lambda: state[0] == "idle")
