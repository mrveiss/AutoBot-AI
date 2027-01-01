# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23314: the OpenAI-compatible speech server, against a stub server on this host through the real client."""

import asyncio
import contextlib
import wave
from unittest.mock import patch

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from autobot_shared import egress_allowlist
from autobot_shared.http_client import get_http_client, reset_http_client_for_new_loop
from autobot_shared.http_egress_guard import EGRESS_POLICY, EgressBlockedError
from voice_processing import providers, speech_server
from voice_processing.providers import (
    ProviderFailed,
    ProviderUnavailable,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    registry_init,
    selection,
)
from voice_processing.providers.speech_server_provider import SpeechServerProvider
from voice_processing.providers.whisper_provider import WhisperProvider

_VERBOSE = {
    "text": "one two",
    "duration": 2.0,
    "segments": [
        {"start": 0.0, "end": 1.0, "text": " one", "avg_logprob": -0.1},
        {"start": 1.0, "end": 2.0, "text": " two"},
    ],
}


class _Stub:
    """Answers the one route and records what arrived."""

    def __init__(self):
        self.status, self.body, self.seen = 200, _VERBOSE, []
        #: A status for ``verbose_json`` only, and what to do as it is refused.
        self.refuses_verbose, self.on_refusal = None, lambda: None

    async def handle(self, request):
        form = await request.post()
        fields = {name: value for name, value in form.items() if name != "file"}
        self.seen.append((request.path, fields, request.headers.get("Authorization")))
        if self.refuses_verbose and fields["response_format"] == "verbose_json":
            self.on_refusal()
            return web.Response(status=self.refuses_verbose)
        if isinstance(self.body, str):
            return web.Response(status=self.status, text=self.body)
        return web.json_response(self.body, status=self.status)


@pytest_asyncio.fixture
async def stub(tmp_path, monkeypatch, speech_vault):
    monkeypatch.setattr(speech_server, "_path", lambda: tmp_path / "speech_server.json")
    egress_allowlist.register_internal_origin_source(speech_server._trusted_origins)  # another test may reset
    reset_http_client_for_new_loop()
    answering = _Stub()
    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", answering.handle)
    async with TestServer(app, host="127.0.0.1") as server:
        answering.address = str(server.make_url("/")).rstrip("/")
        speech_server.save_server(speech_server.clean_server(f"{answering.address}/v1", "model-a"))
        yield answering
    await get_http_client().close()
    reset_http_client_for_new_loop()


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(bytes(64000))  # two seconds
    return str(path)


@pytest.mark.asyncio
async def test_verbose_json_segments_keep_their_times(stub, audio):
    heard = await SpeechServerProvider().transcribe(audio, "lat")

    assert [(s.text, s.start_time, s.end_time) for s in heard] == [("one", 0.0, 1.0), ("two", 1.0, 2.0)]
    path, fields, authorization = stub.seen[0]
    assert path == "/v1/audio/transcriptions" and authorization is None
    assert fields == {"model": "model-a", "response_format": "verbose_json", "language": "lv"}


@pytest.mark.asyncio
async def test_plain_json_is_one_segment_and_the_stored_key_is_sent(stub, audio, speech_vault):
    speech_vault("OPENAI_COMPATIBLE_STT_API_KEY", "k")
    stub.body = {"text": " hello "}

    heard = await SpeechServerProvider().transcribe(audio, providers.AUTO_LANGUAGE)

    assert [(s.text, s.start_time, s.end_time) for s in heard] == [("hello", 0.0, 2.0)]
    assert "language" not in stub.seen[0][1] and stub.seen[0][2] == "Bearer k"


@pytest.mark.asyncio
async def test_an_empty_text_is_no_speech(stub, audio):
    stub.body = {"text": ""}

    assert await SpeechServerProvider().transcribe(audio, "en") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, body, error",
    [
        (401, "secret detail", ProviderUnavailable),
        (403, "secret detail", ProviderUnavailable),
        (500, "secret detail", ProviderFailed),
        (200, {"text": None}, ProviderFailed),
        (200, {"segments": [{"start": 0, "end": 1, "text": None}]}, ProviderFailed),
        (302, "secret detail", ProviderFailed),
        (200, "not json", ProviderFailed),
        (200, {"unexpected": 1}, ProviderFailed),
        (200, {"segments": [{"text": "no times"}]}, ProviderFailed),
    ],
)
async def test_the_server_errors_are_typed_and_carry_none_of_its_text(stub, audio, status, body, error):
    stub.status, stub.body = status, body

    with pytest.raises(error) as raised:
        await SpeechServerProvider().transcribe(audio, "en")

    assert type(raised.value) is error and "secret detail" not in str(raised.value)
    assert not await egress_allowlist.is_internal_origin(stub.address)


@pytest.mark.asyncio
async def test_a_server_that_is_not_there_is_unavailable(stub, audio):
    async with TestServer(web.Application(), host="127.0.0.1") as gone:
        address = str(gone.make_url("/"))
    speech_server.save_server(speech_server.clean_server(address, "model-a"))

    with pytest.raises(ProviderUnavailable):
        await SpeechServerProvider().transcribe(audio, "en")


@pytest.mark.asyncio
async def test_nothing_reaches_the_server_except_through_the_guarded_client(stub, audio):
    """A client of the provider's own would reach the stub while the shared one refuses."""
    refused = EgressBlockedError("refused")
    with patch.object(get_http_client(), "tracked_request", side_effect=refused) as guarded:
        with pytest.raises(ProviderUnavailable):
            await SpeechServerProvider().transcribe(audio, "en")

    assert guarded.call_args.kwargs["guard_egress"] is EGRESS_POLICY
    assert not stub.seen


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 422])
async def test_a_server_without_verbose_json_is_asked_again_for_json(stub, audio, status):
    stub.refuses_verbose, stub.body = status, {"text": "hello"}

    heard = await SpeechServerProvider().transcribe(audio, "en")

    assert [s.text for s in heard] == ["hello"]
    assert [fields["response_format"] for _path, fields, _key in stub.seen] == ["verbose_json", "json"]


@pytest.mark.asyncio
async def test_a_refusal_of_both_shapes_is_a_failure(stub, audio):
    stub.status = 400

    with pytest.raises(ProviderFailed):
        await SpeechServerProvider().transcribe(audio, "en")

    assert len(stub.seen) == 2


@pytest.mark.asyncio
async def test_a_choice_withdrawn_between_the_two_sends_nothing_more(stub, audio, monkeypatch):
    registry = _defaults(monkeypatch, speech_server.SPEECH_SERVER_ID)
    stub.refuses_verbose = 400
    stub.on_refusal = lambda: monkeypatch.setattr(selection, "_stored", lambda: "none")

    with pytest.raises(TranscriptionUnavailableError):
        await registry.transcribe_with_fallback(audio, "en")

    assert len(stub.seen) == 1


@pytest.mark.asyncio
async def test_the_language_the_server_names_is_used_when_none_was_given(stub, audio):
    stub.body = {**_VERBOSE, "language": "English"}

    heard = await SpeechServerProvider().transcribe(audio, providers.AUTO_LANGUAGE)

    assert {s.language for s in heard} == {"en"}


@pytest.mark.asyncio
async def test_an_answer_above_the_limit_is_not_read(stub, audio, monkeypatch):
    monkeypatch.setenv("AUTOBOT_STT_SERVER_ANSWER_MAX_BYTES", "10")

    with pytest.raises(ProviderFailed):
        await SpeechServerProvider().transcribe(audio, "en")


@pytest.mark.asyncio
async def test_nothing_stays_trusted_after_a_request_or_a_cancelled_one(stub, audio):
    await SpeechServerProvider().transcribe(audio, "en")
    assert not await egress_allowlist.is_internal_origin(stub.address)

    with patch.object(get_http_client(), "tracked_request", side_effect=asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await SpeechServerProvider().transcribe(audio, "en")

    assert not await egress_allowlist.is_internal_origin(stub.address)


@pytest.mark.asyncio
async def test_trust_is_for_the_sending_task_alone(stub):
    first, second = "http://127.0.0.1:1", "http://127.0.0.1:2"
    both = asyncio.Barrier(2)

    async def sees(own, other):
        with speech_server.trusted_for_this_request(own, True):
            await both.wait()
            child = await asyncio.create_task(egress_allowlist.is_internal_origin(own))
            mine = await egress_allowlist.is_internal_origin(own)
            theirs = await egress_allowlist.is_internal_origin(other)
            await both.wait()
        return mine, theirs, child

    assert await asyncio.gather(sees(first, second), sees(second, first)) == [(True, False, False)] * 2


@pytest.mark.asyncio
async def test_only_loopback_and_private_addresses_count_as_private(stub):
    assert await speech_server.is_private(stub.address)
    for address in ("http://8.8.8.8:8000", "http://169.254.169.254", "http://100.100.100.200"):
        assert not await speech_server.is_private(address)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "k"])
async def test_a_public_address_is_not_reached_over_http(stub, audio, speech_vault, key):
    if key:
        speech_vault("OPENAI_COMPATIBLE_STT_API_KEY", key)
    speech_server.save_server(speech_server.clean_server("http://8.8.8.8:8000", "model-a"))

    with patch.object(get_http_client(), "tracked_request") as guarded, pytest.raises(ProviderUnavailable):
        await SpeechServerProvider().transcribe(audio, "en")

    guarded.assert_not_called()


@pytest.mark.parametrize(
    "address", ["", "ftp://host", "host:8000", "http://user@host", "http://host?a=1", "http://host#x"]
)
def test_an_address_that_is_not_plain_http_is_refused(address):
    with pytest.raises(ValueError):
        speech_server.clean_server(address, "model-a")


def _defaults(monkeypatch, choice) -> SpeechProviderRegistry:
    monkeypatch.setattr(selection, "_stored", lambda: choice)
    monkeypatch.delenv("TRANSCRIBER_ASR_PROVIDER", raising=False)
    monkeypatch.setattr(WhisperProvider, "is_available", lambda self: False)
    fresh = SpeechProviderRegistry()
    monkeypatch.setattr(providers, "_registry", fresh)
    registry_init.initialize_providers()
    return fresh


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [None, "none", "deepgram"])
async def test_a_configured_server_gets_nothing_unless_it_is_chosen(stub, audio, monkeypatch, choice):
    registry = _defaults(monkeypatch, choice)

    assert not any(isinstance(p, SpeechServerProvider) for p in registry.get_all_providers("en"))
    with contextlib.suppress(TranscriptionUnavailableError, ValueError):  # a local engine here may still run
        await registry.transcribe_with_fallback(audio, "en")

    assert not stub.seen


@pytest.mark.asyncio
async def test_the_chosen_server_gets_the_audio(stub, audio, monkeypatch):
    registry = _defaults(monkeypatch, speech_server.SPEECH_SERVER_ID)

    outcome = await registry.transcribe_with_fallback(audio, "en")

    assert isinstance(outcome.provider, SpeechServerProvider) and len(stub.seen) == 1
