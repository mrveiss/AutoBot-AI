# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the voice routes and the voice connection do with a text: one limit on its length (#24405), and only that
length, never the words, in the audit log (#24443) and in the service log.

The audit tests make real route calls with a marker text and read back what reached ``audit_log``.
"""

from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.voice import TranscriptionFailed, _drop_silence_hallucination
from api.voice import router as voice_router
from api.voice_stream import router as stream_router
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.api_routing.router_routes import effective_routes
from services import speech_output
from services.ai_line_enforcement import Outcome
from services.realtime_mcp_bridge import RealtimeMCPBridge, _ToolEntry
from services.tts_client import TTSClient
from tests.speech.voice_access_24385_test import _call, _voice_api
from tests.speech.voice_stream_access_24385_test import _app as _stream_app
from tests.speech.voice_stream_access_24385_test import _tts as _stream_tts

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
def test_a_line_break_sent_as_two_characters_counts_as_one(route, fixture_wav) -> None:
    lines = "\r\n".join(["x" * 9, "x" * (_LIMIT - 10)])
    with _speech(fixture_wav) as (client, _, _):
        assert _post(client, fixture_wav, route, lines).status_code == 200
        assert _post(client, fixture_wav, route, lines + "x").status_code == 413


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


MARKER = "zebra-marker spoken words"
LENGTH = {"text_length": len(MARKER)}
SAID = {"data": {"text": MARKER}}
STREAMED = {"data": {"text": MARKER, "stream": "true"}}
CLONE = {"data": {"text": MARKER, "consent_self": "true"}, "files": "reference_audio"}
CONSENT = {"self_clone": True}
DENIED = {"reason": "permission_denied", **LENGTH}
AUDIO = {"files": "audio"}

#: (role, path, request, the entry: action, outcome, details)
ENTRIES = [
    ("user", "/speak", SAID, "voice_speak", "success", {"via": "tts_worker", "server_playback": "not-requested"}),
    ("user", "/speak", STREAMED, "voice_speak", "accepted", {"via": "tts_worker", "server_playback": "not-requested"}),
    ("user", "/synthesize", SAID, "voice_synthesize", "success", {}),
    ("user", "/synthesize", STREAMED, "voice_synthesize", "accepted", {}),
    ("admin", "/clone-voice", CLONE, "voice_clone", "success", {"consent": CONSENT}),
    ("user", "/transcribe", AUDIO, "voice_transcribe", "success", {}),
    ("admin", "/listen", {}, "voice_listen", "success", {}),
]
#: Refused by the role table, inside the route: (role, path, request, action)
REFUSALS = [
    ("readonly", "/speak", SAID, "voice_speak"),
    ("readonly", "/synthesize", SAID, "voice_synthesize"),
    ("admin", "/clone-voice", CLONE, "voice_clone"),
]
#: Routes that are given and return no spoken text.
NO_TEXT = {"/limits", "/voices", "/voices/create", "/voices/{voice_id}"}


def _audit(client) -> MagicMock:
    return client.app.state.security_layer.audit_log


def _heard(client) -> None:
    """The recognisers behind ``/listen`` answer with the marker."""
    client.app.state.voice_interface.listen_and_convert_to_text.return_value = {"status": "success", "text": MARKER}


def test_every_route_that_has_text_is_covered() -> None:
    covered = {path for _, path, *_ in ENTRIES}
    assert {mounted.path for mounted in effective_routes(voice_router)} == covered | NO_TEXT


@pytest.mark.parametrize("role, path, sent, action, outcome, extra", ENTRIES)
def test_an_entry_holds_the_length_and_not_the_text(role, path, sent, action, outcome, extra, fixture_wav) -> None:
    result = {"text": MARKER, "language": "en", "confidence": 0.9}
    with _voice_api(role, fixture_wav) as (client, tts):
        tts.stream_or_synthesize.side_effect = _stream_tts(fixture_wav).stream_or_synthesize.side_effect
        _heard(client)
        with patch("api.voice._transcribe_with_whisper", AsyncMock(return_value=result)):
            response = _call(client, fixture_wav, "post", path, sent)
    assert response.status_code == 200, response.text
    _audit(client).assert_called_once_with(action, role, outcome, {**extra, **LENGTH})
    assert "zebra" not in repr(_audit(client).call_args_list)


@pytest.mark.parametrize("role, path, sent, action", REFUSALS)
def test_a_refusal_holds_the_length_and_not_the_text(role, path, sent, action, fixture_wav) -> None:
    with _voice_api(role, fixture_wav) as (client, _):
        client.app.state.security_layer.check_permission = MagicMock(return_value=False)
        response = _call(client, fixture_wav, "post", path, sent)
    assert response.status_code == 403, response.text
    _audit(client).assert_called_once_with(action, role, "denied", DENIED)


def test_a_refused_and_a_failed_listen_hold_no_text(fixture_wav) -> None:
    with _voice_api("admin", fixture_wav) as (client, _):
        client.app.state.voice_interface.listen_and_convert_to_text.return_value = {"status": "error", "message": "m"}
        client.post("/api/voice/listen")
        client.app.state.security_layer.check_permission = MagicMock(return_value=False)
        client.post("/api/voice/listen")
    assert [call.args for call in _audit(client).call_args_list] == [
        ("voice_listen", "admin", "failure", {"reason": "m"}),
        ("voice_listen", "admin", "denied", {"reason": "permission_denied"}),
    ]


def test_a_failed_transcription_is_recorded_without_text(fixture_wav) -> None:
    failed = AsyncMock(side_effect=TranscriptionFailed("Speech transcription failed", 500))
    with _voice_api("user", fixture_wav) as (client, _):
        with patch("api.voice._transcribe_with_whisper", failed):
            response = _call(client, fixture_wav, "post", "/transcribe", AUDIO)
    assert response.status_code == 500
    _audit(client).assert_called_once_with(
        "voice_transcribe", "user", "failure", {"reason": "Speech transcription failed"}
    )


@pytest.mark.parametrize("path", ["/speak", "/synthesize"])
@pytest.mark.parametrize("text, error", [(MARKER, RuntimeError(MARKER)), (MARKER * 500, None)])
def test_a_synthesis_that_fails_or_is_too_long_hands_over_no_text(path, text, error, fixture_wav) -> None:
    with _voice_api("user", fixture_wav) as (client, tts):
        tts.synthesize.side_effect = error
        response = client.post(f"/api/voice{path}", data={"text": text})
    assert response.status_code >= 400
    assert "zebra" not in repr(_audit(client).call_args_list)


@pytest.mark.parametrize("role", ["user", "readonly"])
def test_the_voice_connection_hands_over_no_text(role, fixture_wav) -> None:
    app = _stream_app()
    with (
        patch("api.voice_stream.enforce_ws_origin", AsyncMock(return_value=True)),
        patch("api.voice_stream.authenticate_websocket", AsyncMock(return_value={"username": "bob", "role": role})),
        patch("services.speech_output.resolve_tts_provider", return_value=_stream_tts(fixture_wav)),
        patch("services.speech_output.resolve_voice_id", return_value="alba"),
        TestClient(app).websocket_connect("/api/voice/stream") as socket,
    ):
        if role == "user":
            socket.send_json({"type": "speak", "text": MARKER})
            while socket.receive_json()["type"] != "tts_end":
                pass
    audit = app.state.security_layer.audit_log
    assert audit.call_count == (1 if role == "readonly" else 0)
    assert "zebra" not in repr(audit.call_args_list)


@pytest.mark.asyncio
async def test_a_failed_realtime_tool_call_records_the_kind_of_error_not_its_words() -> None:
    bridge = RealtimeMCPBridge(is_admin=False, server_uris=[])
    bridge._registry = {"flaky": _ToolEntry(server_id="s", server_uri="u", original_name="flaky")}
    run = MagicMock(outcome=Outcome.RUN)
    with (
        patch("services.realtime_mcp_bridge.enforce_line", AsyncMock(return_value=run)),
        patch.object(bridge, "_call_via_transport", AsyncMock(side_effect=ValueError(MARKER))),
        patch("services.realtime_mcp_bridge._audit_log", new_callable=AsyncMock) as audit,
        patch("services.realtime_mcp_bridge.logger") as log,
    ):
        await bridge.call_tool("flaky", {"q": MARKER})
    assert audit.await_args.kwargs["details"]["error"] == "ValueError"
    assert "zebra" not in repr(audit.await_args_list)
    log.warning.assert_called_once()
    assert "zebra" not in repr(log.mock_calls)


def test_a_discarded_transcript_is_logged_by_its_length() -> None:
    with patch("api.voice.is_silence_hallucination", return_value=True), patch("api.voice.logger") as log:
        assert _drop_silence_hallucination(MARKER, "en", "") == ""
    assert log.info.call_args.args[-1] == len(MARKER)
    assert "zebra" not in repr(log.mock_calls)
