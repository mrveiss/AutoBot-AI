# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23066: the OpenAI-compatible speech server speaks only while an administrator chose it, never in place of
another provider or replaced by one, nothing of it is built in, and neither its key nor the text reaches a log or
an answer.

The server is stood in for at the shared HTTP client's session, so the client's own egress guard, the admission of
a private address and the check before the body is sent run as they do in service.
"""

import asyncio
import io
import logging
import struct
import wave
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

import services.provider_key_vault as vault
from api import speech_setup, voice_access
from autobot_shared import egress_allowlist
from autobot_shared.http_client import get_http_client
from services import speech_output
from services.tts_client import TTSWorkerUnavailable
from testkit.speech_routes import speech
from voice_processing import speech_output_server, speech_server
from voice_processing.synthesis import selection
from voice_processing.synthesis.openai_compatible import OpenAICompatibleSynthesis

_NAME = "OPENAI_COMPATIBLE_TTS_API_KEY"
_KEY = "test-key-marker-23066"  # pragma: allowlist secret
_ID = "openai_compatible"
_TEXT = "marker words"
_RESOLVE = speech_output.resolve_tts_provider
#: An address literal: the real guard judges it without a name lookup.
_PUBLIC = "https://8.8.8.8"
_SERVER = {
    "base_url": _PUBLIC,
    "model_id": "model-a",
    "voices": ["ada", "bo"],
    "default_voice": "bo",
    "languages": ["en", "lv-LV"],
}


def _wav_with_a_chunk_past_the_end() -> bytes:
    """A true RIFF size, and a chunk before ``data`` that claims more than the file holds."""
    streamed = _streamed_wav(before_data=b"LIST" + struct.pack("<I", 100_000) + b"INFO")
    return b"RIFF" + struct.pack("<I", len(streamed) - 8) + streamed[8:]


def _streamed_wav(unknown=b"\xff\xff\xff\xff", rate=24000, bits=16, before_data=b"") -> bytes:
    """A WAV as a streaming server sends it: both sizes left as placeholders, by default all ones."""
    fmt = struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * bits // 8, bits // 8, bits)
    return b"RIFF" + unknown + b"WAVEfmt " + fmt + before_data + b"data" + unknown + bytes(480)


class _Reply:
    def __init__(self, status=200, body=None):
        self.status = status
        self.content = self
        self._body = _streamed_wav() if body is None else body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def iter_chunked(self, size):
        for start in range(0, len(self._body), size):
            yield self._body[start : start + size]


@contextmanager
def _answering(reply=None, error=None, before_send=None):
    """The session of the shared client; ``before_send`` runs after the request is built and before it leaves."""
    session = MagicMock()
    session.request = AsyncMock(return_value=reply or _Reply(), side_effect=error)

    async def _session():
        if before_send:
            await asyncio.to_thread(before_send)
        return session

    with patch.object(get_http_client(), "get_session", _session):
        yield session.request


def _name_server(**changed) -> None:
    server = speech_output_server.clean_output_server(**{**_SERVER, **changed})
    speech_output_server.save_output_server(server)


@pytest.fixture(autouse=True)
def install(tmp_path, monkeypatch):
    """A new install with a server named and its key stored, nothing chosen and no privacy switch."""
    monkeypatch.setattr(selection, "_output_choice_path", lambda: tmp_path / "speech_output.json")
    monkeypatch.setattr(speech_output_server, "_path", lambda: tmp_path / "speech_output_server.json")
    monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", "")
    monkeypatch.delenv("AUTOBOT_DISABLE_EXTERNAL_APIS", raising=False)
    egress_allowlist.register_internal_origin_source(speech_server._trusted_origins)  # another test may reset
    monkeypatch.setattr(vault, "_hydrated_keys", {_NAME: _KEY})
    _name_server()


@pytest.fixture()
def chosen():
    selection.set_speech_output_choice(_ID)


@pytest.fixture()
def local_worker():
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=TTSWorkerUnavailable("down"))
    with patch("services.tts_client.get_tts_client", return_value=client):
        yield client


@pytest.mark.parametrize("choice", [None, "local"])
@pytest.mark.asyncio
async def test_it_is_not_used_unless_it_is_the_saved_choice(local_worker, choice):
    selection.set_speech_output_choice(choice)
    with patch("services.speech_output.resolve_voice_id", return_value=""):
        with _answering() as request, pytest.raises(TTSWorkerUnavailable):
            await speech_output.whole_wav(_TEXT)

    request.assert_not_awaited()


def test_the_environment_cannot_choose_it(monkeypatch):
    monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", _ID)

    assert selection.speech_output_choice() is None


@pytest.mark.asyncio
async def test_the_chosen_server_gets_the_prepared_text_and_its_audio_is_marked(chosen):
    with _answering() as request:
        audio = await speech_output.whole_wav("**marker** words", language="en")

    method, url = request.await_args.args
    sent = request.await_args.kwargs
    assert (method, url) == ("POST", f"{_PUBLIC}/v1/audio/speech")
    assert sent["json"] == {"model": "model-a", "voice": "bo", "input": _TEXT, "response_format": "wav"}
    assert sent["headers"]["Authorization"] == f"Bearer {_KEY}"
    assert sent["allow_redirects"] is False
    assert (sent["timeout"].total, sent["timeout"].connect) == (60.0, 10.0)
    assert b"ai-generated" in audio
    with wave.open(io.BytesIO(audio), "rb") as parsed:
        assert (parsed.getframerate(), parsed.getnframes()) == (24000, 240)


@pytest.mark.asyncio
async def test_the_key_is_optional(chosen, monkeypatch):
    monkeypatch.setattr(vault, "_hydrated_keys", {})
    with _answering() as request:
        await speech_output.whole_wav(_TEXT)

    assert "Authorization" not in request.await_args.kwargs["headers"]


@pytest.mark.asyncio
async def test_the_key_is_not_read_from_the_environment(chosen, monkeypatch):
    monkeypatch.setattr(vault, "_hydrated_keys", {})
    monkeypatch.setenv(_NAME, _KEY)
    with _answering() as request:
        await speech_output.whole_wav(_TEXT)

    assert "Authorization" not in request.await_args.kwargs["headers"]


@pytest.mark.parametrize(("named", "asked"), [("ada", "ada"), ("a-worker-voice", "bo")])
@pytest.mark.asyncio
async def test_a_voice_the_caller_names_is_asked_for_only_when_the_server_has_it(chosen, named, asked):
    with _answering() as request:
        await speech_output.whole_wav(_TEXT, voice_id=named)

    assert request.await_args.kwargs["json"]["voice"] == asked


@pytest.mark.parametrize(
    ("now", "refusal"), [("local", TTSWorkerUnavailable), (None, speech_output.SpeechOutputNotConfigured)]
)
@pytest.mark.asyncio
async def test_nothing_is_sent_when_the_choice_changed_in_between(chosen, local_worker, now, refusal):
    with _answering(before_send=lambda: selection.set_speech_output_choice(now)) as request:
        with pytest.raises(refusal):
            await speech_output.whole_wav(_TEXT)

    request.assert_not_awaited()
    local_worker.synthesize.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_other_provider_speaks_when_it_fails(chosen, local_worker):
    with _answering(reply=_Reply(status=500)) as request, pytest.raises(TTSWorkerUnavailable):
        await speech_output.whole_wav(_TEXT)

    assert request.await_count == 1
    local_worker.synthesize.assert_not_awaited()


@pytest.mark.asyncio
async def test_it_does_not_speak_for_a_failing_local_worker(local_worker):
    selection.set_speech_output_choice("local")
    with patch("services.speech_output.resolve_voice_id", return_value=""):
        with _answering() as request, pytest.raises(TTSWorkerUnavailable):
            await speech_output.whole_wav(_TEXT)

    request.assert_not_awaited()
    assert local_worker.synthesize.await_count == 1


@pytest.mark.asyncio
async def test_with_no_server_named_it_sends_nothing_and_offers_nothing(chosen):
    speech_output_server.save_output_server(None)
    provider = OpenAICompatibleSynthesis()
    with _answering() as request, pytest.raises(TTSWorkerUnavailable):
        await speech_output.whole_wav(_TEXT)

    request.assert_not_awaited()
    assert (provider.configured(), provider.supported_languages) == (False, [])
    assert await provider.list_voices() == []
    speech_output.admit_turn_language("ka")  # not "that language is not spoken": synthesis says it cannot


@pytest.mark.parametrize(
    "failure",
    [
        {"reply": _Reply(status=401, body=f"bad key {_KEY} for {_TEXT}".encode())},
        {"reply": _Reply(body=f"not audio {_KEY} {_TEXT}".encode())},
        {"error": asyncio.TimeoutError()},
    ],
)
def test_a_failure_is_the_coded_error_without_the_key_or_the_text(chosen, fixture_wav, failure, caplog):
    with speech(fixture_wav) as (client, _, _), patch.object(speech_output, "resolve_tts_provider", _RESOLVE):
        with _answering(**failure), caplog.at_level(logging.DEBUG):
            response = client.post("/api/voice/synthesize", data={"text": _TEXT})

    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "voice.speech_unavailable"
    assert "The speech server was not used or did not answer" in caplog.text
    for secret in (_KEY, _TEXT):
        assert secret not in response.text
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_an_answer_above_the_limit_is_refused(chosen, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TTS_SERVER_ANSWER_MAX_BYTES", "100")
    with _answering(), pytest.raises(TTSWorkerUnavailable, match="size limit"):
        await speech_output.whole_wav(_TEXT)


@pytest.mark.asyncio
async def test_a_server_on_this_host_is_reached_over_http(chosen):
    _name_server(base_url="http://127.0.0.1:9")
    with _answering() as request:
        await speech_output.whole_wav(_TEXT)

    assert request.await_args.args[1] == "http://127.0.0.1:9/v1/audio/speech"


@pytest.mark.asyncio
async def test_a_public_address_without_https_gets_nothing(chosen):
    _name_server(base_url="http://8.8.8.8")
    with _answering() as request, pytest.raises(TTSWorkerUnavailable, match="needs https"):
        await speech_output.whole_wav(_TEXT)

    request.assert_not_awaited()


def test_a_voice_turn_in_a_language_the_server_does_not_list_is_refused(chosen):
    speech_output.admit_turn_language("lv-LV")
    with pytest.raises(speech_output.SpeechLanguageNotSpoken):
        speech_output.admit_turn_language("ka")


@pytest.mark.asyncio
async def test_a_caller_that_skips_the_speech_entry_still_gets_the_limit(chosen):
    with patch.object(speech_output, "MAX_TEXT_CHARS", 5), _answering() as request:
        with pytest.raises(TTSWorkerUnavailable):
            await OpenAICompatibleSynthesis().synthesize(_TEXT)

    request.assert_not_awaited()


def test_nothing_of_the_server_is_built_in(tmp_path, monkeypatch):
    monkeypatch.setattr(speech_output_server, "_path", lambda: tmp_path / "none.json")

    assert speech_output_server.read_output_server() is None


@pytest.mark.parametrize(
    "changed",
    [
        {"base_url": ""},
        {"model_id": ""},
        {"voices": []},
        {"default_voice": "unlisted"},
        {"languages": []},
        {"languages": ["latvian"]},
        {"base_url": "ftp://8.8.8.8"},
    ],
)
def test_a_part_of_a_server_is_not_one(changed):
    with pytest.raises(ValueError):
        speech_output_server.clean_output_server(**{**_SERVER, **changed})


@pytest.mark.parametrize(
    ("name", "action"),
    [
        ("read_speech_output_server", "speech-setup.output-server.read"),
        ("save_speech_output_server", "speech-setup.output-server"),
    ],
)
def test_the_server_routes_take_the_slm_permission_only(name, action):
    route = next(r for r in speech_setup.router.routes if r.name == name)

    assert [d.dependency.slm_action for d in route.dependencies] == [action]


@pytest.mark.asyncio
async def test_saving_the_server_refuses_public_http_and_chooses_nothing(monkeypatch):
    audit = AsyncMock()
    monkeypatch.setattr(speech_setup, "audit_log_from_request", audit)
    monkeypatch.setattr(speech_setup, "_setup", AsyncMock())
    plain = speech_setup.SpeechOutputServerSettings(**{**_SERVER, "base_url": "http://8.8.8.8"})

    with pytest.raises(HTTPException) as refused:
        await speech_setup.save_speech_output_server(plain, MagicMock())
    assert (refused.value.status_code, refused.value.detail) == (422, "speech_server_needs_https")
    audit.assert_not_awaited()

    await speech_setup.save_speech_output_server(
        speech_setup.SpeechOutputServerSettings(**{**_SERVER, "base_url": f"{_PUBLIC}/v1/"}), MagicMock()
    )
    saved = await speech_setup.read_speech_output_server()

    assert (saved.base_url, saved.languages) == (_PUBLIC, ["en", "lv"])
    assert audit.await_args.kwargs == {"operation": "speech_output.server", "resource": _PUBLIC}
    assert selection.speech_output_choice() is None


@pytest.mark.parametrize(
    "answer",
    [
        _streamed_wav(rate=0),
        _streamed_wav(bits=64),
        _wav_with_a_chunk_past_the_end(),
    ],
    ids=["no-frame-rate", "64-bit-pcm", "oversized-chunk"],
)
@pytest.mark.asyncio
async def test_a_header_that_cannot_be_read_or_written_is_the_typed_failure(chosen, answer):
    with _answering(reply=_Reply(body=answer)), pytest.raises(TTSWorkerUnavailable, match="not a PCM WAV"):
        await speech_output.whole_wav(_TEXT)


@pytest.mark.asyncio
async def test_sizes_left_as_zero_are_placeholders_too(chosen):
    with _answering(reply=_Reply(body=_streamed_wav(unknown=bytes(4)))):
        audio = await speech_output.whole_wav(_TEXT)

    with wave.open(io.BytesIO(audio), "rb") as parsed:
        assert parsed.getnframes() == 240


@pytest.mark.asyncio
async def test_nothing_is_sent_when_the_saved_server_changed_in_between(chosen):
    with _answering(before_send=lambda: _name_server(model_id="model-b")) as request:
        with pytest.raises(TTSWorkerUnavailable, match="server was changed"):
            await speech_output.whole_wav(_TEXT)

    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_voice_taken_off_the_server_is_not_offered_from_a_kept_list(monkeypatch):
    monkeypatch.setattr(voice_access, "_personality_voices", set)
    provider = OpenAICompatibleSynthesis()
    offered = voice_access.OfferedVoices({"role": "user"}, lambda: provider)
    assert await offered.offers("ada")

    _name_server(voices=["bo"])

    assert not await offered.offers("ada")


def test_a_saved_file_with_text_where_a_list_belongs_is_not_read():
    damaged = {**_SERVER, "default_voice": "a", "voices": "ab"}  # read letter by letter it would be two voices
    speech_server.write_saved(speech_output_server._path(), damaged)

    assert speech_output_server.read_output_server() is None
