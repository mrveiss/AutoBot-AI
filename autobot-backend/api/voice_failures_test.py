# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19866: speech output that cannot be produced is answered "not available", whole or streamed."""

import asyncio
import types
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import aiohttp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from api.voice import router as voice_router
from api.voice_failures import SPEECH_UNAVAILABLE_CODE, with_first_chunk
from api.voice_synthesis import _framed_audio_chunks
from auth_middleware import check_admin_permission, get_current_user
from services.tts_client import UNKNOWN_VOICE_DETAIL, TTSClient, TTSVoiceNotFound, TTSWorkerUnavailable
from services.tts_stream_framing import STREAM_VOICE_NOT_FOUND_CODE, TTSStreamFailed, read_stream_frames
from testkit.tts_worker_template import render_template

_ERROR_TEXT = "connect to a-worker-address refused"
_DOWN = [aiohttp.ClientConnectionError(_ERROR_TEXT), TimeoutError(_ERROR_TEXT), TTSWorkerUnavailable(_ERROR_TEXT)]


def _app() -> FastAPI:
    """The voice routes, with the caller let in."""
    app = FastAPI()
    app.include_router(voice_router, prefix="/api/voice")
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[get_current_user] = lambda: {"role": "admin"}
    app.state.security_layer = types.SimpleNamespace(check_permission=lambda *_a: True, audit_log=lambda *_a: None)
    return app


def _post(route: str, error: Exception, data: dict | None = None, files: dict | None = None):
    async def _stream(text, voice_id="", language=""):
        raise error
        yield b""  # makes this an async generator

    tts = create_autospec(TTSClient, instance=True, spec_set=True)
    tts.synthesize.side_effect = error
    tts.stream_or_synthesize.side_effect = _stream
    tts.create_voice.side_effect = error
    with patch("services.speech_output.resolve_tts_provider", return_value=tts):
        client = TestClient(_app(), raise_server_exceptions=False)
        return client.post(f"/api/voice/{route}", data={"text": "hi", "voice_id": "alba", **(data or {})}, files=files)


@pytest.mark.parametrize("error", _DOWN, ids=["unreachable", "too-slow", "server-error"])
@pytest.mark.parametrize("stream", ["false", "true"], ids=["whole", "streamed"])
@pytest.mark.parametrize("route", ["speak", "synthesize"])
def test_a_speech_service_that_is_down_is_a_coded_503(route, stream, error):
    response = _post(route, error, {"stream": stream})

    assert response.status_code == 503
    assert SPEECH_UNAVAILABLE_CODE in response.text
    assert _ERROR_TEXT not in response.text


@pytest.mark.parametrize(
    "failure",
    [
        TTSStreamFailed(_ERROR_TEXT, code="synthesis.failed"),
        TTSStreamFailed("TTS stream truncated mid-chunk"),
    ],
    ids=["worker-error-frame", "cut-off"],
)
def test_a_stream_that_fails_before_its_first_chunk_is_the_coded_503(failure):
    response = _post("synthesize", failure, {"stream": "true"})

    assert response.status_code == 503
    assert SPEECH_UNAVAILABLE_CODE in response.text
    assert _ERROR_TEXT not in response.text


@pytest.mark.parametrize(
    "failure",
    [TTSStreamFailed(_ERROR_TEXT, code=STREAM_VOICE_NOT_FOUND_CODE), TTSVoiceNotFound(_ERROR_TEXT)],
    ids=["error-frame", "worker-404"],
)
@pytest.mark.parametrize("stream", ["false", "true"], ids=["whole", "streamed"])
def test_an_unknown_voice_is_a_coded_404(stream, failure):
    response = _post("synthesize", failure, {"stream": stream})

    assert response.status_code == 404
    assert STREAM_VOICE_NOT_FOUND_CODE in response.text
    assert _ERROR_TEXT not in response.text


def _worker_answering(status: int, detail: str) -> MagicMock:
    """A pooled HTTP client whose every answer is *status* with *detail* as its body."""
    resp = MagicMock(status=status)
    resp.text = AsyncMock(return_value=detail)
    client = MagicMock()
    client.tracked_request.return_value.__aenter__ = AsyncMock(return_value=resp)
    client.tracked_request.return_value.__aexit__ = AsyncMock(return_value=False)
    return client


@pytest.mark.asyncio
async def test_an_unknown_voice_does_not_read_as_a_missing_stream_route():
    worker = _worker_answering(404, f'{{"detail": "{UNKNOWN_VOICE_DETAIL}: gone"}}')
    with patch("services.tts_client.get_http_client", return_value=worker):
        with pytest.raises(TTSVoiceNotFound):
            async for _ in TTSClient().stream_or_synthesize("hi", voice_id="gone"):
                pass

    assert worker.tracked_request.call_count == 1  # no fallback to the whole-utterance route


def test_the_worker_words_an_unknown_voice_as_the_client_reads_it():
    assert f'VoiceNotFound(f"{UNKNOWN_VOICE_DETAIL}: ' in render_template()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 404], ids=["server-error", "no-such-route"])
async def test_a_worker_that_fails_while_creating_a_voice_is_unavailable(status):
    with patch("services.tts_client.get_http_client", return_value=_worker_answering(status, "boom")):
        with pytest.raises(TTSWorkerUnavailable):
            await TTSClient().create_voice("n", b"RIFF")


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [{"error": "unavailable"}, None, ["name"]], ids=["object", "null", "items"])
async def test_a_voice_list_that_is_no_list_is_the_service_unavailable(answer):
    worker = _worker_answering(200, "")
    worker.tracked_request.return_value.__aenter__.return_value.json = AsyncMock(return_value=answer)
    with patch("services.tts_client.get_http_client", return_value=worker):
        with pytest.raises(TTSWorkerUnavailable):
            await TTSClient().list_voices()


@pytest.mark.parametrize("failure", ["unreachable", "server-error"])
def test_the_voice_list_route_is_the_coded_503_while_the_service_is_unavailable(failure):
    worker = _worker_answering(500, "boom")
    if failure == "unreachable":
        worker.tracked_request.side_effect = aiohttp.ClientConnectionError(_ERROR_TEXT)
    with (
        patch("services.tts_client.get_http_client", return_value=worker),
        patch("services.speech_output.resolve_tts_provider", return_value=TTSClient()),
    ):
        response = TestClient(_app(), raise_server_exceptions=False).get("/api/voice/voices")

    assert response.status_code == 503
    assert SPEECH_UNAVAILABLE_CODE in response.text
    assert _ERROR_TEXT not in response.text


@pytest.mark.asyncio
async def test_a_cut_off_frame_is_a_stream_failure():
    content = create_autospec(aiohttp.StreamReader, instance=True)
    content.readexactly.side_effect = [(100).to_bytes(4, "big"), asyncio.IncompleteReadError(b"short", 100)]

    with pytest.raises(TTSStreamFailed, match="truncated mid-chunk"):
        async for _ in read_stream_frames(content, marked=False):
            pass


def test_creating_a_voice_while_the_worker_is_down_is_the_coded_503():
    with patch("api.voice_synthesis.attested_reference", AsyncMock(return_value=(b"RIFF", {}))):
        response = _post(
            "voices/create",
            aiohttp.ClientConnectionError(_ERROR_TEXT),
            {"name": "n"},
            {"audio": ("ref.wav", b"RIFF", "audio/wav")},
        )

    assert response.status_code == 503
    assert SPEECH_UNAVAILABLE_CODE in response.text
    assert _ERROR_TEXT not in response.text


async def _stays() -> bool:
    return False


@pytest.mark.asyncio
async def test_a_client_that_leaves_before_the_first_chunk_ends_the_synthesis(monkeypatch):
    monkeypatch.setattr("api.voice_failures._CLIENT_CHECK_SECONDS", 0.01)
    ended = asyncio.Event()

    async def _chunks():
        try:
            await asyncio.Event().wait()
            yield b"never"
        finally:
            ended.set()

    with pytest.raises(ClientDisconnect):
        await with_first_chunk(_chunks(), AsyncMock(side_effect=[False, True]))
    assert ended.is_set()


@pytest.mark.asyncio
async def test_every_chunk_is_passed_on_in_order():
    async def _chunks():
        yield b"a"
        yield b"b"

    assert [chunk async for chunk in await with_first_chunk(_chunks(), _stays)] == [b"a", b"b"]


@pytest.mark.asyncio
async def test_a_stream_with_no_audio_is_a_failure_not_an_empty_answer():
    async def _chunks():
        return
        yield b""

    with pytest.raises(TTSStreamFailed, match="no audio"):
        await with_first_chunk(_chunks(), _stays)


@pytest.mark.asyncio
@pytest.mark.parametrize(("clips", "framed"), [([b""], []), ([b"", b"ab"], [b"\0\0\0\2ab"])], ids=["none", "one"])
async def test_an_empty_clip_is_not_framed_as_audio(clips, framed):
    async def _stream(text, voice_id="", language=""):
        for clip in clips:
            yield clip

    tts = create_autospec(TTSClient, instance=True, spec_set=True)
    tts.stream_or_synthesize.side_effect = _stream
    with patch("services.speech_output.resolve_tts_provider", return_value=tts):
        assert [chunk async for chunk in _framed_audio_chunks("hi", "alba", "en")] == framed


@pytest.mark.parametrize("stream", ["false", "true"], ids=["whole", "streamed"])
def test_an_address_that_serves_no_speech_routes_is_the_coded_503(stream):
    with (
        patch("services.tts_client.get_http_client", return_value=_worker_answering(404, "Not Found")),
        patch("services.speech_output.resolve_tts_provider", return_value=TTSClient()),
    ):
        client = TestClient(_app(), raise_server_exceptions=False)
        response = client.post("/api/voice/synthesize", data={"text": "hi", "voice_id": "alba", "stream": stream})

    assert response.status_code == 503
    assert SPEECH_UNAVAILABLE_CODE in response.text
