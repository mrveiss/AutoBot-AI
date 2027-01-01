# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One limit on the length of a text to speak, on the routes and on the voice connection (#24405)."""

from contextlib import contextmanager
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.voice import router as voice_router
from api.voice_stream import router as stream_router
from auth_middleware import check_admin_permission, get_current_user
from services import speech_output
from services.tts_client import TTSClient

_LIMIT = 20
_ADMIN = {"username": "bob", "role": "admin"}
_ROUTES = ["speak", "synthesize", "clone-voice"]


class _Allows:
    def check_permission(self, *_args) -> bool:
        return True

    def audit_log(self, *_args) -> None:
        return None


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(voice_router, prefix="/api/voice")
    app.include_router(stream_router, prefix="/api/voice")
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.state.security_layer = _Allows()
    return app


@contextmanager
def _speech(wav: bytes):
    """A client, the speech service behind it and the reading of a clone's reference, with a short limit."""
    tts = create_autospec(TTSClient, instance=True, spec_set=True)
    tts.synthesize.return_value = wav
    tts.clone_voice.return_value = wav

    async def _stream(text, voice_id="", language=""):
        yield wav

    tts.stream_or_synthesize.side_effect = _stream
    attested = AsyncMock(return_value=(wav, {"self_clone": True}))
    with (
        patch.object(speech_output, "MAX_TEXT_CHARS", _LIMIT),
        patch("services.speech_output.resolve_tts_provider", return_value=tts),
        patch("services.speech_output.resolve_voice_id", return_value="alba"),
        patch("api.voice.attested_reference", attested),
        patch("api.voice_stream.enforce_ws_origin", AsyncMock(return_value=True)),
        patch("api.voice_stream.authenticate_websocket", AsyncMock(return_value=_ADMIN)),
    ):
        yield TestClient(_app(), raise_server_exceptions=False), tts, attested


def _post(client: TestClient, wav: bytes, route: str, text: str):
    files = {"reference_audio": ("r.wav", wav, "audio/wav")} if route == "clone-voice" else None
    return client.post(f"/api/voice/{route}", data={"text": text, "consent_self": "true"}, files=files)


@pytest.mark.parametrize("route", _ROUTES)
def test_a_text_at_the_limit_is_spoken(route, fixture_wav) -> None:
    with _speech(fixture_wav) as (client, _, _):
        assert _post(client, fixture_wav, route, "x" * _LIMIT).status_code == 200


@pytest.mark.parametrize("route", _ROUTES)
def test_a_text_above_the_limit_is_refused_before_any_work(route, fixture_wav) -> None:
    with _speech(fixture_wav) as (client, tts, attested):
        response = _post(client, fixture_wav, route, "x" * (_LIMIT + 1))

    assert response.status_code == 413, response.text
    assert "voice.text_too_long" in response.text and f"{_LIMIT} characters" in response.text
    tts.synthesize.assert_not_awaited()
    tts.stream_or_synthesize.assert_not_called()
    tts.clone_voice.assert_not_awaited()
    attested.assert_not_awaited()


def test_the_page_is_told_the_limit(fixture_wav) -> None:
    with _speech(fixture_wav) as (client, _, _):
        assert client.get("/api/voice/limits").json() == {"max_text_chars": _LIMIT}


def _answers(socket, kind: str, text: str) -> list[dict]:
    """Every answer about one sentence, up to its end."""
    socket.send_json({"type": kind, "text": text, "sentence_id": "s1"})
    answers: list[dict] = []
    while not answers or answers[-1]["type"] != "tts_end":
        message = socket.receive_json()
        if message.get("sentence_id") == "s1":
            answers.append(message)
    return answers


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_connection_speaks_a_text_at_the_limit(kind, fixture_wav) -> None:
    with _speech(fixture_wav) as (client, _, _), client.websocket_connect("/api/voice/stream") as socket:
        answers = _answers(socket, kind, "x" * _LIMIT)

    assert [message["type"] for message in answers] == ["tts_start", "tts_audio", "tts_end"]


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_connection_refuses_and_ends_a_text_above_the_limit(kind, fixture_wav) -> None:
    with _speech(fixture_wav) as (client, tts, _), client.websocket_connect("/api/voice/stream") as socket:
        answers = _answers(socket, kind, "x" * (_LIMIT + 1))

    assert [message["type"] for message in answers] == ["error", "tts_end"]
    assert answers[0]["code"] == "voice.text_too_long" and f"{_LIMIT} characters" in answers[0]["message"]
    tts.stream_or_synthesize.assert_not_called()
