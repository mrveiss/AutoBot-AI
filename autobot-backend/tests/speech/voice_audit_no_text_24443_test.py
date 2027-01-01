# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No voice route hands recognised or spoken text to the audit log, only its length (#24443).

Real route calls carry a marker text; what reached ``audit_log`` is read back from its recorded arguments.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from api.voice import TranscriptionFailed
from api.voice import router as voice_router
from services.ai_line_enforcement import Outcome
from services.realtime_mcp_bridge import RealtimeMCPBridge, _ToolEntry
from tests.speech.voice_access_24385_test import _call, _voice_api
from tests.speech.voice_stream_access_24385_test import _app, _tts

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
    assert {route.path for route in voice_router.routes} == covered | NO_TEXT


@pytest.mark.parametrize("role, path, sent, action, outcome, extra", ENTRIES)
def test_an_entry_holds_the_length_and_not_the_text(role, path, sent, action, outcome, extra, fixture_wav) -> None:
    result = {"text": MARKER, "language": "en", "confidence": 0.9}
    with _voice_api(role, fixture_wav) as (client, tts):
        tts.stream_or_synthesize.side_effect = _tts(fixture_wav).stream_or_synthesize.side_effect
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
    app = _app()
    with (
        patch("api.voice_stream.enforce_ws_origin", AsyncMock(return_value=True)),
        patch("api.voice_stream.authenticate_websocket", AsyncMock(return_value={"username": "bob", "role": role})),
        patch("services.speech_output.resolve_tts_provider", return_value=_tts(fixture_wav)),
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
    ):
        await bridge.call_tool("flaky", {"q": MARKER})
    assert audit.await_args.kwargs["details"]["error"] == "ValueError"
    assert "zebra" not in repr(audit.await_args_list)
