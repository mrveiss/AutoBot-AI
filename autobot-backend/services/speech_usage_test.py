# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One usage record per request to an external speech provider, with a cost that may be unknown (#24516)."""

import asyncio
import io
import json
import threading
import wave
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from autobot_shared.async_compat import pending_background_tasks
from autobot_shared.http_client_manager import _ask_send_check
from autobot_shared.time_utils import now_utc
from services import speech_usage
from services.llm_cost_tracker import LLMCostTracker
from services.tts_client import TTSWorkerUnavailable
from voice_processing import providers as speech
from voice_processing import speech_output_server, speech_server
from voice_processing.synthesis import openai_compatible


class _Redis:
    """The few commands the usage records use, kept in memory."""

    def __init__(self):
        self.lists, self.hashes, self._queued = {}, {}, []

    def pipeline(self):
        return _Pipe(self)

    def records(self):
        return [json.loads(raw) for raw in self.lists.get(speech_usage.RECORDS_KEY, [])]


class _Pipe:
    def __init__(self, redis):
        self._redis, self._reads = redis, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def lpush(self, key, value):
        self._redis.lists.setdefault(key, []).insert(0, value)

    async def hincrbyfloat(self, key, field, value):
        stored = self._redis.hashes.setdefault(key, {})
        stored[field] = float(stored.get(field, 0)) + value

    async def ltrim(self, key, start, end):
        self._redis.lists[key] = self._redis.lists.get(key, [])[start : end + 1]

    async def expire(self, *args):
        return None

    def hgetall(self, key):
        self._reads.append(dict(self._redis.hashes.get(key, {})))

    async def execute(self):
        return self._reads


@pytest.fixture
def redis(monkeypatch):
    store = _Redis()
    tracker = LLMCostTracker()
    monkeypatch.setattr(tracker, "get_redis", AsyncMock(return_value=store))
    monkeypatch.setattr("services.llm_cost_tracker.get_cost_tracker", lambda: tracker)
    return store


async def _written():
    await asyncio.gather(*(t for t in pending_background_tasks() if t.get_name() == "speech-usage"))


async def _totals():
    await _written()
    return await speech_usage.get_speech_usage(now_utc(), now_utc())


def _wav(seconds: float = 1.0) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(bytes(int(16000 * seconds)))
    return buffer.getvalue()


# --- speech output -----------------------------------------------------------------------------------------------


def _server_answers(monkeypatch, status: int = 200, raises: BaseException | None = None):
    """The named speech server, reached through a client that runs the send check as the shared one does."""
    server = MagicMock(model_id="voice-model", voices=["one"], default_voice="one", base_url="https://speech.invalid")

    class _Client:
        @asynccontextmanager
        async def tracked_request(self, method, url, **kwargs):
            await _ask_send_check(kwargs)
            if raises is not None:
                raise raises
            yield MagicMock(status=status)

    async def at_addresses(checked, path, headers, attempt):
        return await attempt("https://speech.invalid" + path, {})

    monkeypatch.setattr(speech_output_server, "read_output_server", lambda: server)
    monkeypatch.setattr(speech_server, "checked_server", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(speech_server, "at_checked_addresses", at_addresses)
    monkeypatch.setattr(speech_server, "read_bounded", AsyncMock(return_value=_wav()))
    monkeypatch.setattr(openai_compatible, "get_http_client", _Client)
    monkeypatch.setattr(openai_compatible, "vault_key", lambda *a: None)
    monkeypatch.setattr(openai_compatible, "_still_chosen", lambda s: None)


def _say():
    return openai_compatible.OpenAICompatibleSynthesis().synthesize("Hello there")


@pytest.mark.asyncio
async def test_a_spoken_text_leaves_one_record_with_an_unknown_cost_and_no_text(redis, monkeypatch):
    _server_answers(monkeypatch)
    await _say()
    totals = await _totals()
    (record,) = redis.records()
    assert record["cost_usd"] is None and record["success"] is True
    assert (record["model"], record["direction"]) == ("voice-model", "output")
    assert record["characters"] == len("Hello there")
    assert "Hello" not in json.dumps(record) and "speech.invalid" not in json.dumps(record)
    assert (totals["requests"], totals["unknown_cost_requests"], totals["known_cost_usd"]) == (1, 1, 0.0)
    assert list(redis.hashes) == [f"{speech_usage.DAILY_KEY}:{now_utc():%Y-%m-%d}"]  # no language-model total
    assert list(redis.lists) == [speech_usage.RECORDS_KEY]  # not the language-model list


@pytest.mark.asyncio
async def test_a_failed_request_is_recorded_by_its_kind_only(redis, monkeypatch):
    _server_answers(monkeypatch, status=500)
    with pytest.raises(TTSWorkerUnavailable):
        await _say()
    assert (await _totals())["failed"] == 1
    assert redis.records()[0]["error_kind"] == "TTSWorkerUnavailable"


@pytest.mark.asyncio
async def test_a_request_stopped_midway_counts(redis, monkeypatch):
    _server_answers(monkeypatch, raises=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await _say()
    await _written()
    assert [r["error_kind"] for r in redis.records()] == ["stopped"]


@pytest.mark.asyncio
async def test_a_request_that_never_connected_is_not_one(redis, monkeypatch):
    refused = aiohttp.ClientConnectorError(MagicMock(), OSError("refused"))
    _server_answers(monkeypatch, raises=refused)
    with pytest.raises(TTSWorkerUnavailable):
        await _say()
    await _written()
    assert redis.records() == []


@pytest.mark.asyncio
async def test_a_text_refused_before_it_is_sent_is_not_one(redis, monkeypatch):
    _server_answers(monkeypatch)

    def refuse(server):
        raise TTSWorkerUnavailable("no longer chosen")

    monkeypatch.setattr(openai_compatible, "_still_chosen", refuse)
    with pytest.raises(TTSWorkerUnavailable):
        await _say()
    await _written()
    assert redis.records() == []


@pytest.mark.asyncio
async def test_a_store_that_fails_does_not_break_speech(redis, monkeypatch):
    _server_answers(monkeypatch)
    monkeypatch.setattr(redis, "pipeline", MagicMock(side_effect=ConnectionError("down")))
    assert await _say()
    await _written()


# --- recognition -------------------------------------------------------------------------------------------------


class _Recogniser(speech.SpeechProvider):
    provider_name = "Test recogniser"
    supported_languages = ["en"]

    def __init__(self, external: bool = True, sends: int = 1, per_request: int = 1, fails: bool = False):
        self.is_external, self._sends, self._fails = external, sends, fails
        self.sends_per_request = per_request

    async def transcribe(self, audio_path, language=None):
        for _ in range(self._sends):
            await asyncio.to_thread(speech.confirm_still_chosen, self.provider_name)
        if self._fails:
            raise speech.ProviderFailed(f"could not read {audio_path}")
        return []


async def _recognise(provider, path):
    registry = speech.SpeechProviderRegistry()
    registry.register("en", provider)
    registry.declare_opt_in(provider, lambda: True)
    return await registry.transcribe_with_fallback(str(path), "en")


@pytest.fixture
def recording(tmp_path):
    path = tmp_path / "private-name.wav"
    path.write_bytes(_wav(2.0))
    return path


@pytest.mark.asyncio
async def test_a_recognition_records_its_seconds(redis, recording):
    await _recognise(_Recogniser(), recording)
    (row,) = (await _totals())["rows"]
    assert (row["direction"], row["unit"], row["amount"], row["requests"]) == ("recognition", "seconds", 2.0, 1)
    assert row["unknown_cost_requests"] == 1


@pytest.mark.asyncio
async def test_an_unknown_length_is_counted_and_not_added_as_zero(redis, tmp_path):
    path = tmp_path / "audio.ogg"
    await asyncio.to_thread(path.write_bytes, b"not a wav")
    await _recognise(_Recogniser(), path)
    (row,) = (await _totals())["rows"]
    assert (row["amount"], row["amount_unknown_requests"]) == (0.0, 1)


@pytest.mark.asyncio
async def test_a_failed_recognition_holds_no_path(redis, recording):
    with pytest.raises(speech.TranscriptionUnavailableError):
        await _recognise(_Recogniser(fails=True), recording)
    await _written()
    (record,) = redis.records()
    assert record["success"] is False and "private-name" not in json.dumps(record)


@pytest.mark.asyncio
@pytest.mark.parametrize("sends,per_request,outcomes", [(2, 2, [None]), (1, 2, [None]), (2, 1, ["retried", None])])
async def test_requests_are_counted_from_what_was_sent(redis, recording, sends, per_request, outcomes):
    await _recognise(_Recogniser(sends=sends, per_request=per_request), recording)
    await _written()
    assert [r["error_kind"] for r in reversed(redis.records())] == outcomes


@pytest.mark.asyncio
async def test_this_servers_own_engine_is_not_recorded(redis, recording):
    await _recognise(_Recogniser(external=False), recording)
    await _written()
    assert redis.records() == []


# --- stop and backlog --------------------------------------------------------------------------------------------


class _HeldInAThread(_Recogniser):
    """Prepares in a worker thread, as the Google ones do, until the test lets it go on to send."""

    def __init__(self):
        super().__init__()
        self.started, self.release, self.finished = threading.Event(), threading.Event(), threading.Event()
        self.left = False

    def _job(self):
        self.started.set()
        self.release.wait(5)
        try:
            speech.confirm_still_chosen(self.provider_name)
            self.left = True  # the send would follow here
        finally:
            self.finished.set()

    async def transcribe(self, audio_path, language=None):
        await asyncio.to_thread(self._job)
        return []


@pytest.mark.asyncio
async def test_nothing_leaves_after_a_stop(redis, recording):
    provider = _HeldInAThread()
    task = asyncio.create_task(_recognise(provider, recording))
    assert await asyncio.to_thread(provider.started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    provider.release.set()
    assert await asyncio.to_thread(provider.finished.wait, 5)
    await _written()
    assert provider.left is False and redis.records() == []


@pytest.mark.asyncio
async def test_a_full_backlog_drops_the_record_and_not_the_speech(redis, recording, monkeypatch):
    monkeypatch.setattr(speech_usage, "MAX_PENDING", 0)
    await _recognise(_Recogniser(), recording)
    await _written()
    assert redis.records() == []
