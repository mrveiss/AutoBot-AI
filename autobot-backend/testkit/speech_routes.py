# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voice routes and the voice connection over a stand-in speech service, for tests of what they speak."""

from contextlib import contextmanager
from unittest.mock import AsyncMock, create_autospec, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.voice import router as voice_router
from api.voice_stream import router as stream_router
from auth_middleware import check_admin_permission, get_current_user
from services import speech_output
from voice_processing.synthesis.local_worker import WORKER_SPEECH_LANGUAGES, LocalWorkerSynthesis

LIMIT = 20
_ADMIN = {"username": "bob", "role": "admin"}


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
def speech(wav: bytes):
    """A client, the speech service behind it and the reading of a clone's reference, with a short limit."""
    tts = create_autospec(LocalWorkerSynthesis, instance=True)
    tts.supported_languages = WORKER_SPEECH_LANGUAGES
    tts.synthesize.return_value = wav
    tts.clone_voice.return_value = wav

    async def _stream(text, voice_id="", language=""):
        yield wav

    tts.stream_or_synthesize.side_effect = _stream
    attested = AsyncMock(return_value=(wav, {"self_clone": True}))
    with (
        patch.object(speech_output, "MAX_TEXT_CHARS", LIMIT),
        patch("services.speech_output.resolve_tts_provider", return_value=tts),
        patch("services.speech_output.resolve_voice_id", return_value="alba"),
        patch("api.voice.attested_reference", attested),
        patch("api.voice_stream.enforce_ws_origin", AsyncMock(return_value=True)),
        patch("api.voice_stream.authenticate_websocket", AsyncMock(return_value=_ADMIN)),
    ):
        yield TestClient(_app(), raise_server_exceptions=False), tts, attested


def post(client: TestClient, wav: bytes, route: str, text: str):
    files = {"reference_audio": ("r.wav", wav, "audio/wav")} if route == "clone-voice" else None
    return client.post(f"/api/voice/{route}", data={"text": text, "consent_self": "true"}, files=files)


def answers(socket, kind: str, text: str) -> list[dict]:
    """Every answer about one sentence, up to its end."""
    socket.send_json({"type": kind, "text": text, "sentence_id": "s1"})
    seen: list[dict] = []
    while not seen or seen[-1]["type"] != "tts_end":
        message = socket.receive_json()
        if message.get("sentence_id") == "s1":
            seen.append(message)
    return seen
