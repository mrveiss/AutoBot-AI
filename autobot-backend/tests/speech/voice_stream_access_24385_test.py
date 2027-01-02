# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voice connection asks the same right and offers the same voices as the routes (#24385).

The real ``SecurityLayer`` role table and the real rule of ``api/voice_access.py`` run. Who is signed in,
the speech service and the origin check are stood in for.
"""

import base64
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api.voice_stream import router as voice_stream_router
from security_layer import SecurityLayer
from services.tts_client import TTSClient, TTSWorkerUnavailable

VOICES = [
    {"id": "alba", "name": "Alba", "builtin": True},
    {"id": "own00001", "name": "Somebody", "builtin": False},
]


def _tts(wav: bytes):
    tts = create_autospec(TTSClient, instance=True, spec_set=True)
    tts.list_voices.return_value = VOICES

    async def _stream(text, voice_id="", language=""):
        yield wav

    tts.stream_or_synthesize.side_effect = _stream
    return tts


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(voice_stream_router, prefix="/api/voice")
    security = SecurityLayer()
    security.enable_auth, security.roles = True, {}  # the built-in role table
    security.audit_log = MagicMock()
    app.state.security_layer = security
    return app


@contextmanager
def _connection(role: str, wav: bytes):
    """A socket signed in as *role*, with the speech client and the active personality behind it."""
    tts = _tts(wav)
    profile = SimpleNamespace(voice_id="pers0001", voice_ids={})
    manager = MagicMock()
    manager.get_active_profile.return_value = profile
    with (
        patch("api.voice_stream.enforce_ws_origin", AsyncMock(return_value=True)),
        patch("api.voice_stream.authenticate_websocket", AsyncMock(return_value={"username": "bob", "role": role})),
        patch("services.speech_output.resolve_tts_provider", return_value=tts),
        patch("services.speech_output.resolve_voice_id", side_effect=lambda voice_id, language: voice_id or "pers0001"),
        patch("api.voice_access.get_personality_manager", return_value=manager),
        TestClient(_app()).websocket_connect("/api/voice/stream") as socket,
    ):
        yield socket, tts, profile


def _say(socket, voice_id: str, kind: str = "speak_sentence", sentence_id: str = "s1") -> dict:
    """The first answer about the sentence that is not a state or a start."""
    socket.send_json({"type": kind, "text": "hello", "voice_id": voice_id, "sentence_id": sentence_id})
    while True:
        message = socket.receive_json()
        if message.get("sentence_id") == sentence_id and message["type"] != "tts_start":
            break
    answer = message
    while message["type"] not in ("tts_end", "error"):
        message = socket.receive_json()
    return answer


@pytest.mark.parametrize("role", ["readonly"])
def test_a_role_without_the_right_is_closed(role, fixture_wav) -> None:
    with _connection(role, fixture_wav) as (socket, _, _):
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert (closed.value.code, closed.value.reason) == (4003, "Voice permission required")


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
@pytest.mark.parametrize(
    "role, voice_id, spoken",
    [
        ("user", "own00001", False),
        ("editor", "no-such", False),
        ("user", "alba", True),
        ("operator", "alba", True),
        ("developer", "alba", True),
        ("operator", "own00001", False),
        ("developer", "own00001", False),
        ("user", "pers0001", True),
        ("user", "", True),
        ("admin", "own00001", True),
    ],
)
def test_a_frame_is_spoken_only_in_an_offered_voice(kind, role, voice_id, spoken, fixture_wav) -> None:
    with _connection(role, fixture_wav) as (socket, tts, _):
        answer = _say(socket, voice_id, kind)
        if not spoken:  # an open older page waits for the end before it goes on with the replies behind it
            socket.send_json({"type": "ping"})  # so a missing end fails here and does not hang
            assert socket.receive_json() == {"type": "tts_end", "sentence_id": "s1"}
    assert tts.stream_or_synthesize.call_count == (1 if spoken else 0)
    if spoken:
        assert answer["type"] == "tts_audio" and base64.b64decode(answer["data"])
    else:
        assert (answer["type"], answer["code"], answer["sentence_id"]) == ("error", "voice.not_offered", "s1")


def test_the_voices_are_listed_once_and_the_personality_is_read_for_every_sentence(fixture_wav) -> None:
    with _connection("user", fixture_wav) as (socket, tts, profile):
        assert _say(socket, "alba", sentence_id="s1")["type"] == "tts_audio"
        assert _say(socket, "own00001", sentence_id="s2")["code"] == "voice.not_offered"
        profile.voice_id = "own00001"  # an administrator puts it on the personality
        assert _say(socket, "own00001", sentence_id="s3")["type"] == "tts_audio"
        assert tts.list_voices.await_count == 1


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_a_sentence_whose_voice_cannot_be_checked_is_still_ended(kind, fixture_wav) -> None:
    with _connection("user", fixture_wav) as (socket, tts, _):
        tts.list_voices.side_effect = TTSWorkerUnavailable("down")
        socket.send_json({"type": kind, "text": "hello", "voice_id": "alba", "sentence_id": "s1"})
        answers = []
        while not answers or answers[-1]["type"] != "tts_end":
            message = socket.receive_json()
            if message.get("sentence_id") == "s1":
                answers.append(message)
    assert [message["type"] for message in answers] == ["error", "tts_end"]
    assert (answers[0]["code"], answers[0]["audio_sent"]) == ("voice.speech_unavailable", False)
    tts.stream_or_synthesize.assert_not_called()


def test_a_failed_listing_is_not_kept(fixture_wav) -> None:
    with _connection("user", fixture_wav) as (socket, tts, _):
        tts.list_voices.side_effect = [TTSWorkerUnavailable("down"), VOICES]
        assert _say(socket, "alba", sentence_id="s1")["code"] == "voice.speech_unavailable"
        assert _say(socket, "alba", sentence_id="s2")["type"] == "tts_audio"
        assert tts.list_voices.await_count == 2


def test_an_unreadable_personality_index_offers_no_personality_voice(real_personality_service, tmp_path) -> None:
    manager = real_personality_service.PersonalityManager()  # a plain import gives the root conftest's stand-in
    manager._index_path = tmp_path / "index.json"
    manager._index_path.write_text("not json", encoding="utf-8")
    assert manager.get_active_profile(require_index=True) is None
