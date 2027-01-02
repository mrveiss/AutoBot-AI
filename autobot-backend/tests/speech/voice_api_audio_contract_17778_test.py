# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Characterization of the synthesis API's audio contract (#17778).

``/voice/speak`` and ``/voice/synthesize`` return the worker's WAV, with the
synthetic marker added to its metadata (#23396), as ``audio/wav`` (or
length-prefixed chunks when ``stream`` is set), and
``/voice/speak`` reports server-side playback through ``X-Server-Playback``
rather than the body (#17779). The voice id each request ends up synthesised with
comes from ``resolve_voice_id``, whose priority order is pinned below.
"""

import io
import wave
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.voice import router as voice_router
from auth_middleware import get_current_user
from security_layer import SecurityLayer
from services.synthetic_audio import UnmarkableAudio, mark_wav_synthetic
from services.tts_client import TTSClient
from voice_interface import VoiceInterface


def _app(*, interface=None, allowed: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(voice_router, prefix="/api/voice")
    security = create_autospec(SecurityLayer, instance=True, spec_set=True)
    security.check_permission.return_value = allowed
    app.state.security_layer = security
    if interface is not None:
        app.state.voice_interface = interface
    return app


def _tts(wav: bytes, chunks: list[bytes] | None = None):
    tts = create_autospec(TTSClient, instance=True, spec_set=True)
    tts.synthesize.return_value = wav

    async def _stream(text, voice_id="", language=""):
        for chunk in chunks or []:
            yield chunk

    tts.stream_or_synthesize.side_effect = _stream
    return tts


@pytest.fixture
def post(real_personality_service):
    """POST to a synthesis route with the TTS client and voice resolver spec'd."""

    def _post(app: FastAPI, route: str, tts, **form):
        resolver = create_autospec(real_personality_service.resolve_voice_id)
        resolver.return_value = "RESOLVED"
        with (
            patch("services.speech_output.resolve_tts_provider", return_value=tts),
            patch("services.speech_output.resolve_voice_id", resolver),
        ):
            response = TestClient(app).post(f"/api/voice/{route}", data={"text": "hello", **form})
        return response, resolver

    return _post


@pytest.mark.parametrize("route", ["speak", "synthesize"])
def test_the_whole_utterance_is_the_workers_wav_marked(route, fixture_wav, post) -> None:
    tts = _tts(fixture_wav)
    response, resolver = post(_app(), route, tts, voice_id="alba", language="en")
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["content-disposition"] == "attachment; filename=speech.wav"
    assert response.content == mark_wav_synthetic(fixture_wav)
    resolver.assert_called_once_with("alba", "en")
    tts.synthesize.assert_awaited_once_with("hello", voice_id="RESOLVED", language="en")


@pytest.mark.parametrize("route", ["speak", "synthesize"])
def test_stream_returns_length_prefixed_wav_chunks_with_a_framing_header(route, make_wav, post) -> None:
    chunks = [make_wav(frames=240), make_wav(frames=480)]
    response, _ = post(_app(), route, _tts(b"", chunks), stream="true")
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["x-audio-framing"] == "length-prefixed-wav"
    marked = [mark_wav_synthetic(c) for c in chunks]
    assert response.content == b"".join(len(c).to_bytes(4, "big") + c for c in marked)


def test_speak_reports_playback_not_requested_by_default(fixture_wav, post) -> None:
    response, _ = post(_app(), "speak", _tts(fixture_wav))
    assert response.headers["x-server-playback"] == "not-requested"


def test_synthesize_has_no_playback_header(fixture_wav, post) -> None:
    response, _ = post(_app(), "synthesize", _tts(fixture_wav))
    assert "x-server-playback" not in response.headers


def test_play_locally_without_a_local_interface_is_unavailable_but_still_audio(fixture_wav, post) -> None:
    response, _ = post(_app(), "speak", _tts(fixture_wav), play_locally="true")
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["x-server-playback"] == "unavailable"
    assert response.content == mark_wav_synthetic(fixture_wav)


@pytest.mark.parametrize(("status", "header"), [("success", "played"), ("error", "failed")])
def test_play_locally_reports_the_local_outcome_in_the_header(status, header, fixture_wav, post) -> None:
    interface = create_autospec(VoiceInterface, instance=True, spec_set=True)
    interface.speak_text.return_value = {"status": status, "message": "m"}
    response, _ = post(_app(interface=interface), "speak", _tts(fixture_wav), play_locally="true")
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["x-server-playback"] == header
    interface.speak_text.assert_awaited_once_with("hello", mark_wav_synthetic(fixture_wav))


def test_play_locally_cannot_be_combined_with_stream(fixture_wav, post) -> None:
    response, _ = post(_app(), "speak", _tts(fixture_wav), play_locally="true", stream="true")
    assert response.status_code == 400
    assert response.headers["content-type"] == "application/json"


@pytest.mark.parametrize("route", ["speak", "synthesize"])
def test_a_denied_caller_gets_json_403_and_no_synthesis(route, fixture_wav, post) -> None:
    tts = _tts(fixture_wav)
    response, _ = post(_app(allowed=False), route, tts)
    assert response.status_code == 403
    tts.synthesize.assert_not_awaited()


# ---- resolve_voice_id priority --------------------------------------------


@pytest.fixture
def with_profile(real_personality_service):
    """Make the real ``resolve_voice_id`` see *profile* as the active one."""
    module = real_personality_service

    def _with(profile):
        manager = create_autospec(module.PersonalityManager, instance=True, spec_set=True)
        manager.get_active_profile.return_value = profile
        return patch.object(module, "get_personality_manager", return_value=manager)

    return _with


@pytest.fixture
def profile(real_personality_service):
    return real_personality_service.PersonalityProfile(
        id="p", name="P", voice_id="profile-voice", voice_ids={"lv": "lv-voice"}
    )


@pytest.mark.parametrize(
    ("request_voice", "language", "expected"),
    [
        ("explicit", "lv", "explicit"),
        ("", "lv", "lv-voice"),
        ("", "en", "profile-voice"),
        ("", "", "profile-voice"),
    ],
)
def test_voice_priority_request_then_profile_per_language_then_profile(
    real_personality_service, with_profile, profile, request_voice, language, expected
) -> None:
    with with_profile(profile):
        assert real_personality_service.resolve_voice_id(request_voice, language) == expected


def test_a_profile_with_no_voice_resolves_to_the_empty_default(real_personality_service, with_profile) -> None:
    with with_profile(real_personality_service.PersonalityProfile(id="p", name="P")):
        assert real_personality_service.resolve_voice_id("", "en") == ""


def test_no_active_profile_resolves_to_the_empty_default(real_personality_service, with_profile) -> None:
    with with_profile(None):
        assert real_personality_service.resolve_voice_id("", "en") == ""


def test_a_failing_profile_lookup_resolves_to_the_empty_default(real_personality_service) -> None:
    module = real_personality_service
    manager = create_autospec(module.PersonalityManager, instance=True, spec_set=True)
    manager.get_active_profile.side_effect = RuntimeError("store down")
    with patch.object(module, "get_personality_manager", return_value=manager):
        assert module.resolve_voice_id("", "en") == ""


# ---- synthetic marker inside the WAV (#23396) -------------------------------


def _decoded(wav_bytes: bytes) -> tuple:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        return wav.getnframes(), wav.getframerate(), wav.getnchannels(), wav.readframes(wav.getnframes())


def _is_marked_and_unchanged(got: bytes, original: bytes) -> bool:
    size_is_true = int.from_bytes(got[4:8], "little") == len(got) - 8
    marker_is_there = b"ICMT" in got and b"X-Synthetic-Audio: ai-generated\0" in got
    return size_is_true and marker_is_there and _decoded(got) == _decoded(original)


@pytest.mark.parametrize("route", ["speak", "synthesize"])
def test_each_whole_and_streamed_wav_says_inside_that_it_is_synthetic(route, make_wav, post) -> None:
    chunks = [make_wav(frames=240), make_wav(frames=481, width=1)]  # the second has odd-sized data
    whole, _ = post(_app(), route, _tts(chunks[1]))
    streamed, _ = post(_app(), route, _tts(b"", chunks), stream="true")

    assert _is_marked_and_unchanged(whole.content, chunks[1])
    body, frames = streamed.content, []
    while body:
        size = int.from_bytes(body[:4], "big")
        frames.append(body[4 : 4 + size])
        body = body[4 + size :]
    assert [_is_marked_and_unchanged(got, sent) for got, sent in zip(frames, chunks, strict=True)] == [True, True]


def test_a_cloned_voice_wav_is_marked_too(fixture_wav) -> None:
    tts = create_autospec(TTSClient, instance=True, spec_set=True)
    tts.clone_voice.return_value = fixture_wav
    attested = AsyncMock(return_value=(b"ref", "self"))
    with (
        patch("services.speech_output.resolve_tts_provider", return_value=tts),
        patch("api.voice.attested_reference", attested),
    ):
        app = _app()
        app.dependency_overrides[get_current_user] = lambda: {"username": "u", "role": "admin"}
        response = TestClient(app).post(
            "/api/voice/clone-voice", data={"text": "hello"}, files={"reference_audio": ("r.wav", fixture_wav)}
        )

    assert response.status_code == 200
    assert _is_marked_and_unchanged(response.content, fixture_wav)


@pytest.mark.parametrize("data", [b"wav-1", b"RIFF\xff\xff\xff\xffWAVE"], ids=["not-a-wav", "wrong-size"])
def test_bytes_the_marker_cannot_be_placed_in_are_returned_as_they_are(data) -> None:
    assert mark_wav_synthetic(data) == data


def _with_size(wav_bytes: bytes, at: int, size: int) -> bytes:
    return wav_bytes[:at] + size.to_bytes(4, "little") + wav_bytes[at + 4 :]


@pytest.mark.parametrize("placeholder", [0, 0xFFFFFFFF])
def test_streaming_placeholders_are_replaced_by_true_sizes_and_marked(placeholder, make_wav) -> None:
    original = make_wav(frames=240)
    data_size_at = original.index(b"data") + 4
    streamed = _with_size(_with_size(original, 4, placeholder), data_size_at, placeholder)

    assert _is_marked_and_unchanged(mark_wav_synthetic(streamed), original)


def test_a_zero_data_size_before_all_the_audio_is_a_placeholder_when_the_file_size_is_right(make_wav) -> None:
    original = make_wav(frames=240)
    unsized = _with_size(original, original.index(b"data") + 4, 0)

    assert _is_marked_and_unchanged(mark_wav_synthetic(unsized), original)


def test_a_wav_whose_chunks_do_not_add_up_is_not_sent(make_wav, post) -> None:
    broken = make_wav(frames=240) + b"trailing"

    with pytest.raises(UnmarkableAudio):
        mark_wav_synthetic(broken)
    response, _ = post(_app(), "synthesize", _tts(broken))

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "voice.speech_unavailable"
