# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The live audio channel over a real socket (#22986).

The speech detector is a stand-in that calls a loud window speech, the recogniser a mock, and the leases are kept
in memory: these tests are about who is served, what the page is told and what is written down.
"""

import asyncio
import json
import logging
import time
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api import voice_stream
from services import voice_audio_limits as limits
from services import voice_audio_partials, voice_audio_session
from voice_processing import by_choice, hallucination_filter
from voice_processing import providers as speech
from voice_processing import speech_stream
from voice_processing.providers import selection
from voice_processing.speech_detection import SpeechDetectionUnavailable

PATH = "/api/voice/stream/audio"
MARKER = "zanzibarmarker"
START = {"type": "start", "sample_rate": 16000, "encoding": "pcm_s16le", "channels": 1, "silence_ms": 500}
USER = {"username": "someone", "user_id": "u-1", "role": "user"}


class _LoudIsSpeech:
    def __call__(self, window) -> float:
        return float(np.abs(window).mean() > 0.1)

    def reset(self) -> None:
        pass


class _Leases:
    """``LeaderLease`` over a dict."""

    held: dict = {}

    def __init__(self, key, *, worker_id, **_unused) -> None:
        self.key, self.worker_id = key, worker_id

    async def hold_or_refresh(self):
        return self.held.setdefault(self.key, self.worker_id) == self.worker_id

    async def release(self) -> None:
        if self.held.get(self.key) == self.worker_id:
            del self.held[self.key]


@pytest.fixture(name="served")
def _served(monkeypatch):
    """The app, its security layer and the recogniser."""
    _Leases.held = {}
    monkeypatch.setattr(limits, "LeaderLease", _Leases)
    monkeypatch.setattr(limits, "_open_sessions", 0)
    monkeypatch.setattr(limits, "_recognitions", {})
    monkeypatch.setattr(limits, "IDLE_SECONDS", 5)  # a message that never comes fails a test instead of hanging it
    monkeypatch.setattr(voice_audio_partials, "_open_guessers", set())
    monkeypatch.setattr(voice_audio_partials, "_guessing", False)
    monkeypatch.setattr(selection, "recognition_choice", lambda: selection.LOCAL)
    monkeypatch.setattr(voice_stream, "authenticate_websocket", AsyncMock(return_value=dict(USER)))
    segmenter = AsyncMock(side_effect=lambda silence_ms: speech_stream.SpeechSegmenter(_LoudIsSpeech(), silence_ms))
    monkeypatch.setattr(speech_stream, "open_live_segmenter", segmenter)
    heard = {"text": MARKER, "language": "en", "confidence": 0.9}
    recognise = AsyncMock(return_value=heard)
    monkeypatch.setattr(voice_stream, "recognise_clip", recognise)
    app = FastAPI()
    app.include_router(voice_stream.router, prefix="/api/voice")
    app.state.security_layer = MagicMock()
    app.state.security_layer.check_permission.return_value = True
    return TestClient(app), app.state.security_layer, recognise


def _utterance(socket) -> None:
    """One utterance and the silence that ends it."""
    loud = np.full(10 * speech_stream.WINDOW_SAMPLES, 8000, dtype="<i2").tobytes()
    socket.send_bytes(loud)
    socket.send_bytes(bytes(20 * speech_stream.WINDOW_SAMPLES * 2))


def _open(socket, **start) -> dict:
    socket.send_json({**START, **start})
    ready = socket.receive_json()
    assert ready["type"] == "ready"
    return ready


def _until(socket, kind: str) -> dict:
    while (message := socket.receive_json())["type"] != kind:
        pass
    return message


def _closed(socket) -> int:
    with pytest.raises(WebSocketDisconnect) as closed:
        while True:
            socket.receive_json()
    return closed.value.code


async def _never_recognises(*_args, **_kwargs):
    await asyncio.sleep(3600)


def _audited(security) -> None:
    """Wait for the audit record: the app writes it on its own thread, after it has closed the socket."""
    for _tick in range(500):
        if any(call.args[0] == "voice_audio_stream" for call in security.audit_log.call_args_list):
            return
        time.sleep(0.01)


def test_without_a_sign_in_the_channel_is_closed(served, monkeypatch):
    client, _security, recognise = served
    monkeypatch.setattr(voice_stream, "authenticate_websocket", AsyncMock(return_value=None))
    with client.websocket_connect(PATH) as socket:
        assert _closed(socket) == 4001
    recognise.assert_not_awaited()


def test_the_channel_asks_the_same_right_as_the_voice_routes(served):
    client, security, _recognise = served
    security.check_permission.return_value = False
    with client.websocket_connect(PATH) as socket:
        assert _closed(socket) == 4003
    security.check_permission.assert_called_with("user", "allow_voice_listen")


def test_a_foreign_origin_is_refused(served):
    client, _security, _recognise = served
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(PATH, headers={"origin": "https://elsewhere.example"}):
            pass
    assert refused.value.code == 1008
    voice_stream.authenticate_websocket.assert_not_awaited()


def test_nothing_configured_is_said_before_any_audio(served, monkeypatch):
    client, _security, recognise = served
    monkeypatch.setattr(selection, "recognition_choice", lambda: None)
    with client.websocket_connect(PATH) as socket:
        assert socket.receive_json() == {"type": "error", "code": "speech.not_configured"}
        assert _closed(socket) == 4009
    recognise.assert_not_awaited()


def test_a_missing_detector_is_said(served, monkeypatch):
    client, _security, _recognise = served
    monkeypatch.setattr(speech_stream, "open_live_segmenter", AsyncMock(side_effect=SpeechDetectionUnavailable()))
    with client.websocket_connect(PATH) as socket:
        socket.send_json(START)
        assert socket.receive_json()["code"] == "voice.speech_detection_unavailable"
        assert _closed(socket) == 4009


@pytest.mark.parametrize(
    "first",
    [
        {"type": "ping"},
        {**START, "sample_rate": 48000},
        {**START, "channels": 2},
        {**START, "language": "en\nforged"},
        {**START, "silence_ms": "long"},
    ],
)
def test_the_first_message_must_be_a_valid_start(served, first):
    client, _security, _recognise = served
    with client.websocket_connect(PATH) as socket:
        socket.send_json(first)
        assert socket.receive_json()["code"] == "voice.bad_frame"
        assert _closed(socket) == 1008


@pytest.mark.parametrize("frame", [b"\x00" * 3, bytes(32002), b""])
def test_an_odd_oversized_or_empty_frame_closes_the_channel(served, frame):
    client, _security, _recognise = served
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        socket.send_bytes(frame)
        assert socket.receive_json()["code"] == "voice.bad_frame"
        assert _closed(socket) == 1008


def test_audio_far_ahead_of_real_time_closes_the_channel(served):
    client, _security, _recognise = served
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        for _second in range(8):
            socket.send_bytes(bytes(32000))
        assert _until(socket, "error")["code"] == "voice.audio_too_fast"


def test_finals_come_in_the_order_spoken_for_the_caller(served):
    client, _security, recognise = served
    recognise.side_effect = [{"text": "one", "language": "en"}, {"text": "two", "language": "en"}]
    with client.websocket_connect(PATH) as socket:
        ready = _open(socket, language="lv", previous_language="de")
        assert ready["max_frame_bytes"] == limits.MAX_FRAME_BYTES and ready["partials"] is True
        _utterance(socket)
        _utterance(socket)
        finals = [_until(socket, "final"), _until(socket, "final")]
    assert [(f["utterance"], f["text"]) for f in finals] == [(1, "one"), (2, "two")]
    first = recognise.await_args_list[0]
    assert first.args[0].startswith(b"RIFF") and first.args[1:] == ("audio/wav", "lv", "")
    assert first.kwargs == {"user_id": "u-1", "previous_language": "de"}


def test_nothing_said_reaches_the_log_or_the_audit(served, caplog):
    client, security, _recognise = served
    caplog.set_level(logging.DEBUG)
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        _utterance(socket)
        assert _until(socket, "final")["text"] == MARKER
        socket.send_json({"type": "nonsense"})  # the server closes; leaving first would cancel the app
        assert _closed(socket) == 1008
        _audited(security)
    assert MARKER not in caplog.text
    assert MARKER not in json.dumps([call.args for call in security.audit_log.call_args_list])
    assert security.audit_log.call_args.args[:3] == ("voice_audio_stream", "user", "failure")
    assert security.audit_log.call_args.args[3]["utterances"] == 1


def test_a_transcript_the_silence_filter_drops_is_not_logged_either(served, caplog):
    from api import voice

    client, _security, recognise = served
    caplog.set_level(logging.DEBUG)

    async def filtered(*_args, **_kwargs):
        return {"text": voice._drop_silence_hallucination(f"[{MARKER}]", "en", "en"), "language": "en"}

    recognise.side_effect = filtered
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        _utterance(socket)
        assert _until(socket, "final")["text"] == ""
    assert "discarded" in caplog.text and MARKER not in caplog.text


def test_the_channel_keeps_reading_while_recognition_is_running(served):
    client, _security, recognise = served
    recognise.side_effect = _never_recognises
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        _utterance(socket)
        _until(socket, "speech_end")
        socket.send_json({"type": "ping"})
        assert socket.receive_json() == {"type": "pong"}


def test_an_utterance_over_the_pending_bound_is_refused_and_counted(served, monkeypatch):
    client, _security, recognise = served
    monkeypatch.setattr(limits, "PENDING_UTTERANCES", 1)
    dropped = MagicMock()
    monkeypatch.setattr(voice_audio_session, "record_message_dropped", dropped)
    recognise.side_effect = _never_recognises
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        for _spoken in range(3):
            _utterance(socket)
        refused = _until(socket, "error")
    assert (refused["code"], refused["utterance"]) == ("voice.recognition_behind", 3)
    dropped.assert_called_once()


def test_a_failing_provider_is_named_by_its_code_and_the_session_goes_on(served):
    client, _security, recognise = served
    recognise.side_effect = by_choice._refusal_for(speech.PROVIDER_FAILED)
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        _utterance(socket)
        assert _until(socket, "error") == {
            "type": "error",
            "code": "speech.provider_failed",
            "utterance": 1,
            "pending": 0,
        }
        socket.send_json({"type": "ping"})
        assert socket.receive_json() == {"type": "pong"}


def test_a_choice_withdrawn_mid_session_ends_it(served):
    client, _security, recognise = served
    recognise.side_effect = by_choice._refusal_for(speech.NOT_CONFIGURED)
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        _utterance(socket)
        assert _until(socket, "error")["code"] == "speech.not_configured"
        assert _closed(socket) == 4009


def test_stop_ends_the_utterance_and_reset_drops_it(served):
    client, _security, recognise = served
    loud = np.full(10 * speech_stream.WINDOW_SAMPLES, 8000, dtype="<i2").tobytes()
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        socket.send_bytes(loud)
        socket.send_json({"type": "reset"})
        assert [socket.receive_json()["type"] for _ in range(2)] == ["speech_start", "speech_cancel"]
        socket.send_bytes(loud)
        socket.send_json({"type": "stop"})
        assert _until(socket, "final")["utterance"] == 2
    recognise.assert_awaited_once()


def test_a_third_session_of_one_user_is_refused_and_a_closed_one_frees_its_slot(served):
    client, _security, _recognise = served
    with client.websocket_connect(PATH) as first, client.websocket_connect(PATH) as second:
        _open(first)
        _open(second)
        with client.websocket_connect(PATH) as third:
            assert third.receive_json()["code"] == "voice.too_many_sessions"
            assert _closed(third) == 4029
    assert _Leases.held == {} and limits._open_sessions == 0


@pytest.mark.parametrize(("limit", "code"), [("MAX_SESSION_SECONDS", "voice.session_ended"), ("IDLE_SECONDS", "")])
def test_a_session_ends_by_time(served, monkeypatch, limit, code):
    client, _security, _recognise = served
    with client.websocket_connect(PATH) as socket:
        monkeypatch.setattr(limits, limit, 0.2)
        socket.send_json(START)
        assert socket.receive_json()["type"] == "ready"
        if code:
            assert socket.receive_json()["code"] == code
        assert _closed(socket) == 1000


def test_a_sign_in_that_stops_counting_ends_the_session(served, monkeypatch):
    client, _security, _recognise = served
    monkeypatch.setattr(limits, "HEARTBEAT_SECONDS", 0.1)
    monkeypatch.setattr(voice_stream, "authenticate_websocket", AsyncMock(side_effect=[dict(USER), None]))
    with client.websocket_connect(PATH) as socket:
        socket.send_json(START)
        assert _until(socket, "error")["code"] == "voice.authentication_required"
        assert _closed(socket) == 4001


def test_a_right_withdrawn_mid_session_ends_it_and_is_not_audited_as_a_success(served, monkeypatch):
    client, security, _recognise = served
    monkeypatch.setattr(limits, "HEARTBEAT_SECONDS", 0.1)
    security.check_permission.side_effect = [True, False]
    with client.websocket_connect(PATH) as socket:
        socket.send_json(START)
        assert _until(socket, "error")["code"] == "voice.permission_required"
        assert _closed(socket) == 4003
        _audited(security)
    assert security.audit_log.call_args.args[:3] == ("voice_audio_stream", "user", "failure")


def test_a_partial_is_sent_while_the_sentence_is_spoken_and_logs_nothing(served, monkeypatch):
    client, _security, recognise = served
    monkeypatch.setattr(voice_audio_partials, "PARTIAL_INTERVAL_SECONDS", 0.1)
    loggable = []

    async def guess(*_args, **kwargs):
        assert kwargs["partial"] is True
        loggable.append(hallucination_filter.text_for_log(MARKER))
        return {"text": "so far"}

    recognise.side_effect = guess
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        socket.send_bytes(np.full(10 * speech_stream.WINDOW_SAMPLES, 8000, dtype="<i2").tobytes())
        assert _until(socket, "partial") == {"type": "partial", "utterance": 1, "revision": 1, "text": "so far"}
    assert loggable == [hallucination_filter.WITHHELD_TEXT]


def test_a_silent_page_is_not_closed_while_its_words_are_being_recognised(served, monkeypatch):
    client, _security, recognise = served
    monkeypatch.setattr(limits, "IDLE_SECONDS", 0.3)

    async def slow(*_args, **_kwargs):
        await asyncio.sleep(1.0)
        return {"text": "late", "language": "en"}

    recognise.side_effect = slow
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        _utterance(socket)
        assert _until(socket, "final")["text"] == "late"
        assert _closed(socket) == 1000


def test_a_final_with_no_place_to_run_is_refused(served, monkeypatch):
    client, _security, recognise = served
    monkeypatch.setattr(limits, "RECOGNITIONS_PER_WORKER", 0)
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        _utterance(socket)
        refused = _until(socket, "error")
    assert (refused["code"], refused["utterance"]) == ("voice.recognition_behind", 1)
    recognise.assert_not_awaited()


def test_a_flood_of_messages_closes_the_channel(served, monkeypatch):
    client, _security, _recognise = served
    monkeypatch.setattr(limits, "MESSAGES_PER_SECOND", 2)
    with client.websocket_connect(PATH) as socket:
        _open(socket)
        for _message in range(30):
            socket.send_json({"type": "ping"})
        assert _until(socket, "error")["code"] == "voice.audio_too_fast"
        assert _closed(socket) == 1008
