# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may use each route of the ``/voice`` router, ``api/voice.py``'s with ``api/voice_synthesis.py`` in it (#24385).

The real gates run: ``check_admin_permission``, ``get_current_user`` and ``SecurityLayer.check_permission``.
Only who is signed in, the speech services and the audit writes are stood in for.
"""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth_middleware
from api import voice_access
from api.voice import router as voice_router
from autobot_shared.api_routing.router_routes import effective_routes
from security_layer import SecurityLayer
from services.tts_client import TTSClient
from testkit.canonical_gate import no_user_middleware, real_admin_gate

VOICES = [
    {"id": "alba", "name": "Alba", "builtin": True},
    {"id": "own00001", "name": "Somebody", "builtin": False, "created": "c", "consent": {"speaker": "A Person"}},
    {"id": "pers0001", "name": "Assistant", "builtin": False, "created": "c", "consent": None},
]

# (method, path, request keywords)
SPEECH = [
    ("get", "/voices", {}),
    ("post", "/speak", {"data": {"text": "hello"}}),
    ("post", "/synthesize", {"data": {"text": "hello"}}),
    ("post", "/transcribe", {"files": "audio"}),
    ("get", "/limits", {}),
]
ADMIN_ONLY = [
    ("post", "/listen", {}),
    ("post", "/clone-voice", {"data": {"text": "hello", "consent_self": "true"}, "files": "reference_audio"}),
    ("post", "/voices/create", {"data": {"name": "n", "consent_self": "true"}, "files": "audio"}),
    ("delete", "/voices/own00001", {}),
]


def _tts(wav: bytes):
    tts = create_autospec(TTSClient, instance=True, spec_set=True)
    tts.synthesize.return_value = wav
    tts.clone_voice.return_value = wav
    tts.list_voices.return_value = [dict(voice) for voice in VOICES]
    tts.create_voice.return_value = {"id": "new00001", "name": "n"}
    tts.delete_voice.return_value = True
    return tts


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(voice_router, prefix="/api/voice")
    security = SecurityLayer()
    security.enable_auth, security.roles = True, {}  # the built-in role table
    security.audit_log = MagicMock()
    app.state.security_layer = security
    app.state.voice_interface = MagicMock()
    app.state.voice_interface.listen_and_convert_to_text = AsyncMock(return_value={"status": "success", "text": "t"})
    return app


@contextmanager
def _voice_api(role: str | None, wav: bytes):
    """A client signed in with *role* (None: no login), and the speech client behind the routes."""
    user = {"username": "bob", "role": role} if role else None
    tts = _tts(wav)
    profile = SimpleNamespace(voice_id="pers0001", voice_ids={})
    manager = MagicMock()
    manager.get_active_profile.return_value = profile
    with real_admin_gate(no_user_middleware(), gates=("check_admin_permission", "get_current_user")) as wire:
        from tests.conftest import load_real_auth_middleware

        with (
            patch.object(load_real_auth_middleware(), "resolve_human_user", AsyncMock(return_value=user)),
            patch("auth_rbac.audit_role_denied"),
            patch("services.speech_output.resolve_tts_provider", return_value=tts),
            patch("services.speech_output.resolve_voice_id", return_value="alba"),
            patch("api.voice_access.get_personality_manager", return_value=manager),
            patch("api.voice.attested_reference", AsyncMock(return_value=(wav, {"self_clone": True}))),
            patch("api.voice_synthesis.attested_reference", AsyncMock(return_value=(wav, {"self_clone": True}))),
            patch(
                "api.voice._transcribe_with_whisper",
                AsyncMock(return_value={"text": "t", "language": "en", "confidence": 0.9}),
            ),
        ):
            yield wire(TestClient(_app(), raise_server_exceptions=False)), tts


def _call(client: TestClient, wav: bytes, method: str, path: str, kwargs: dict):
    sent = dict(kwargs)
    if "files" in sent:
        sent["files"] = {sent["files"]: ("clip.wav", wav, "audio/wav")}
    return getattr(client, method)(f"/api/voice{path}", **sent)


#: (signed-in role, answer); None is a request without a login.
RIGHT_HOLDERS = [
    ("user", 200),
    ("editor", 200),
    ("operator", 200),
    ("developer", 200),
    ("admin", 200),
    ("readonly", 403),
    (None, 401),
]
ADMINS_ONLY = [
    ("user", 403),
    ("editor", 403),
    ("operator", 403),
    ("developer", 403),
    ("readonly", 403),
    (None, 401),
    ("admin", 200),
]


@pytest.mark.parametrize("role, status", RIGHT_HOLDERS)
@pytest.mark.parametrize("method, path, kwargs", SPEECH)
def test_speech_routes_take_the_voice_right(role, status, method, path, kwargs, fixture_wav) -> None:
    with _voice_api(role, fixture_wav) as (client, _):
        response = _call(client, fixture_wav, method, path, kwargs)
    assert response.status_code == status, response.text


@pytest.mark.parametrize("role, status", ADMINS_ONLY)
@pytest.mark.parametrize("method, path, kwargs", ADMIN_ONLY)
def test_the_other_routes_take_an_administrator(role, status, method, path, kwargs, fixture_wav) -> None:
    with _voice_api(role, fixture_wav) as (client, tts):
        response = _call(client, fixture_wav, method, path, kwargs)
    assert response.status_code == status, response.text
    if status != 200:
        tts.clone_voice.assert_not_awaited()
        tts.create_voice.assert_not_awaited()
        tts.delete_voice.assert_not_awaited()
        client.app.state.voice_interface.listen_and_convert_to_text.assert_not_awaited()


def test_a_user_is_listed_the_built_in_and_personality_voices_without_their_records(fixture_wav) -> None:
    with _voice_api("user", fixture_wav) as (client, _):
        listed = client.get("/api/voice/voices").json()
    assert listed == [
        {"id": "alba", "name": "Alba", "builtin": True},
        {"id": "pers0001", "name": "Assistant", "builtin": False},
    ]


def test_an_administrator_is_listed_everything(fixture_wav) -> None:
    with _voice_api("admin", fixture_wav) as (client, _):
        assert client.get("/api/voice/voices").json() == VOICES


@pytest.mark.parametrize("route", ["speak", "synthesize"])
@pytest.mark.parametrize(
    "role, voice_id, status",
    [
        ("user", "own00001", 403),
        ("user", "no-such", 403),
        ("user", "alba", 200),
        ("user", "pers0001", 200),
        ("admin", "own00001", 200),
    ],
)
def test_only_an_administrator_names_any_voice(route, role, voice_id, status, fixture_wav) -> None:
    with _voice_api(role, fixture_wav) as (client, tts):
        response = client.post(f"/api/voice/{route}", data={"text": "hello", "voice_id": voice_id})
    assert response.status_code == status, response.text
    assert tts.synthesize.await_count == (1 if status == 200 else 0)


@pytest.mark.parametrize("role, status", [("user", 403), ("editor", 403), ("admin", 200)])
def test_only_an_administrator_plays_on_the_servers_speakers(role, status, fixture_wav) -> None:
    with _voice_api(role, fixture_wav) as (client, _):
        client.app.state.voice_interface.speak_text = AsyncMock(return_value={"status": "success"})
        response = client.post("/api/voice/speak", data={"text": "hello", "play_locally": "true"})
    assert response.status_code == status, response.text
    assert client.app.state.voice_interface.speak_text.await_count == (1 if status == 200 else 0)


@pytest.mark.parametrize("method, path, status", [("get", "/voices", 200), ("post", "/speak", 401)])
def test_the_service_key_reaches_only_the_list(method, path, status, fixture_wav) -> None:
    sent = {"headers": {"X-Internal-API-Key": "k"}}
    if method == "post":
        sent["data"] = {"text": "hello"}
    with (
        _voice_api(None, fixture_wav) as (client, _),
        patch("auth_service_opt_in.verify_internal_api_key", return_value=True),
        patch("auth_service_opt_in._audit_admission", AsyncMock(return_value=True)),
    ):
        response = getattr(client, method)(f"/api/voice{path}", **sent)
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json() == VOICES


def _gates(dependant) -> set:
    found = set()
    for sub in dependant.dependencies:
        found |= {sub.call} | _gates(sub)
    return found


def test_every_route_states_its_own_gate() -> None:
    admin = auth_middleware.check_admin_permission
    signed_in = auth_middleware.get_current_user
    listing = voice_access.require_voice_list
    speaker = voice_access.require_speaker
    expected = {
        ("POST", "/listen"): {admin, signed_in},
        ("POST", "/speak"): {signed_in},
        ("POST", "/synthesize"): {signed_in},
        ("POST", "/clone-voice"): {admin, signed_in},
        ("GET", "/limits"): {speaker, signed_in},
        ("GET", "/voices"): {listing, signed_in},
        ("POST", "/voices/create"): {admin, signed_in},
        ("DELETE", "/voices/{voice_id}"): {admin},
        ("POST", "/transcribe"): {signed_in},
    }
    assert not voice_router.dependencies
    gates = {admin, signed_in, listing, speaker}
    stated = {
        (method, mounted.path): gates & _gates(mounted.route.dependant)
        for mounted in effective_routes(voice_router)
        for method in mounted.methods
    }
    assert stated == expected


def test_the_built_in_voices_are_asked_for_once_across_requests(fixture_wav) -> None:
    with _voice_api("user", fixture_wav) as (client, tts):
        for _ in range(2):
            assert client.post("/api/voice/synthesize", data={"text": "hello", "voice_id": "alba"}).status_code == 200
    assert tts.list_voices.await_count == 1


def test_only_a_voice_marked_as_built_in_is_offered_to_everybody(fixture_wav) -> None:
    with _voice_api("user", fixture_wav) as (client, tts):
        tts.list_voices.return_value = [{"id": "other001", "name": "Other", "builtin": "false"}]
        asked = client.post("/api/voice/synthesize", data={"text": "hello", "voice_id": "other001"})
        listed = client.get("/api/voice/voices")
    assert asked.status_code == 403
    assert "other001" not in listed.text
