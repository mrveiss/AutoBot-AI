# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No path of a transcript holds audio that grows with the recording (#23731).

The recording is 30 minutes of generated tone with short pauses; the recognisers are fakes. Each path is held to
two limits: no WAV read asks for more than :data:`_LARGEST_READ`, and all that Python and numpy allocate while it
runs stays under :data:`_MOST_HELD`, which is far below the size of the recording. The second catches a read made
any other way: ``Path.read_bytes``, a whole decode, an array of the whole file.
"""

import contextlib
import hashlib
import math
import struct
import sys
import tracemalloc
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from media.audio import chunked_transcription
from media.audio.diarization_service import SpeakerSegment
from media.audio.pipeline import LanguageGuess
from transcriber.draft import SeparationResult
from transcriber.per_turn import RecordingRoute, draft_per_turn, with_stretches
from transcriber.routes.recordings import _generate_waveform
from transcriber.turn_language import TurnLanguageRoute
from voice_processing.long_audio import transcribe_within_limit
from voice_processing.providers import SpeechProviderRegistry, TranscriptSegment, whisper_provider
from voice_processing.providers.cloud.assemblyai_provider import AssemblyAIProvider
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
from voice_processing.providers.vosk_provider import VoskProvider

_RATE = 16_000
_SECONDS = 30 * 60
_FILE_BYTES = _SECONDS * _RATE * 2  # about 58 MB
_LARGEST_READ = 2 * 1024 * 1024
_MOST_HELD = 24 * 1024 * 1024
#: One second in this many is silent: somewhere quiet to cut at.
_PAUSE_EVERY = 27
_TURN_MAX = 30


@pytest.fixture(scope="module")
def recording(tmp_path_factory) -> str:
    path = tmp_path_factory.mktemp("long") / "long.wav"
    tone = b"".join(struct.pack("<h", int(9000 * math.sin(i / 6))) for i in range(_RATE))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(_RATE)
        for second in range(_SECONDS):
            out.writeframes(bytes(2 * _RATE) if second % _PAUSE_EVERY == _PAUSE_EVERY - 1 else tone)
    return str(path)


@pytest.fixture(autouse=True)
def _limits(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS", str(_TURN_MAX))
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "5")
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "60")
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CHUNK_SECONDS", "50")


@contextlib.contextmanager
def _bounded_blocks():
    """Fail when the code inside reads a large block, or holds much of the recording by any other way."""
    reads: list[int] = []
    original = wave.Wave_read.readframes

    def readframes(self, frames):
        reads.append(min(frames, self.getnframes()) * self.getnchannels() * self.getsampwidth())
        return original(self, frames)

    already = tracemalloc.is_tracing()
    if not already:
        tracemalloc.start()
    tracemalloc.reset_peak()
    before = tracemalloc.get_traced_memory()[0]
    try:
        with patch.object(wave.Wave_read, "readframes", readframes):
            yield
        held = tracemalloc.get_traced_memory()[1] - before
    finally:
        if not already:
            tracemalloc.stop()
    assert all(size <= _LARGEST_READ for size in reads), f"one read asked for {max(reads)} bytes"
    assert held <= _MOST_HELD, f"{held} bytes were held at once"


def test_the_limits_refuse_a_read_of_the_whole_recording(recording):
    """The guard itself: both ways of reading everything fail it."""
    with pytest.raises(AssertionError, match="one read"):
        with _bounded_blocks():
            with wave.open(recording, "rb") as source:
                source.readframes(source.getnframes())
    with pytest.raises(AssertionError, match="held at once"):
        with _bounded_blocks():
            with open(recording, "rb") as handle:
                assert len(handle.read()) > _FILE_BYTES


class _Recogniser:
    """A provider that notes the audio it is handed, without keeping any of it."""

    provider_name, is_external, diarizes = "fake", False, False

    def __init__(self, texts=("word",)):
        self.digest, self.seconds, self.texts = hashlib.sha256(), [], texts

    def is_available(self):
        return True

    async def transcribe(self, audio_path, language=None):
        with wave.open(audio_path, "rb") as piece:
            length = piece.getnframes() / piece.getframerate()
            while frames := piece.readframes(_RATE):
                self.digest.update(frames)
        self.seconds.append(length)
        word = [{"word": self.texts[0], "start": 1.0, "end": 2.0}]
        return [TranscriptSegment(text, 1.0, 2.0, 0.9, words=word) for text in self.texts]


def _registry(provider) -> SpeechProviderRegistry:
    registry = SpeechProviderRegistry()
    registry.register("lv", provider)
    return registry


def _one_turn(start=0.0, end=float(_SECONDS)) -> SeparationResult:
    return SeparationResult("ran", turns=[SpeakerSegment("A", start, end)])


def _digest_of(path: str) -> str:
    digest = hashlib.sha256()
    with wave.open(path, "rb") as source:
        while frames := source.readframes(_RATE):
            digest.update(frames)
    return digest.hexdigest()


@pytest.mark.asyncio
async def test_a_very_long_turn_is_transcribed_in_pieces_with_nothing_lost_or_heard_twice(recording):
    fake = _Recogniser()
    with _bounded_blocks():
        draft = await draft_per_turn(_registry(fake), recording, _one_turn(), RecordingRoute("lv", "lv"))

    assert max(fake.seconds) <= _TURN_MAX + 2 and len(fake.seconds) >= _SECONDS // _TURN_MAX
    assert sum(fake.seconds) == pytest.approx(_SECONDS, abs=0.01)
    assert fake.digest.hexdigest() == _digest_of(recording)  # every sample once, in order
    assert {s.label for s in draft.segments} == {"A"} and draft.noise_turns == 0
    starts = [s.start_time for s in draft.segments]
    assert starts == sorted(starts) and starts[-1] > _SECONDS - _TURN_MAX  # on the recording's clock
    assert all(s.words[0]["start"] == pytest.approx(s.start_time) for s in draft.segments)


@pytest.mark.asyncio
async def test_a_long_turn_is_cut_in_its_pauses(recording):
    fake = _Recogniser()
    draft = await draft_per_turn(_registry(fake), recording, _one_turn(end=120.0), RecordingRoute("lv", "lv"))
    cuts = [s.start_time - 1.0 for s in draft.segments][1:]  # the fake's words begin one second into a piece
    assert cuts and all((cut % _PAUSE_EVERY) >= _PAUSE_EVERY - 1.001 for cut in cuts)


@pytest.mark.asyncio
async def test_noise_in_any_piece_of_a_long_turn_counts_the_turn_once(recording):
    fake = _Recogniser(texts=("word", "Subtitles by the Amara.org community"))
    registry = SpeechProviderRegistry()
    registry.register("en", fake)
    draft = await draft_per_turn(registry, recording, _one_turn(end=90.0), RecordingRoute("en", "en"))
    assert len(fake.seconds) >= 3 and draft.noise_turns == 1


class _Ear:
    def rank(self, path):
        return [LanguageGuess("lv", 0.9)]


@pytest.mark.asyncio
async def test_judging_the_language_of_a_long_turn_reads_blocks(recording):
    turns = _one_turn().turns
    with _bounded_blocks():
        route = TurnLanguageRoute(recording, "lv", None, _Ear())
        assert await route.only_language(turns) == "lv"


@pytest.mark.asyncio
async def test_the_stretches_of_a_recording_without_turns_are_judged_and_heard_in_blocks(recording):
    fake = _Recogniser()
    with _bounded_blocks():
        judged = with_stretches(recording, SeparationResult("unavailable"))
        route = TurnLanguageRoute(recording, "lv", None, _Ear())
        await draft_per_turn(_registry(fake), recording, judged, route)
    assert max(fake.seconds) <= _TURN_MAX + 2


@pytest.mark.asyncio
async def test_a_provider_with_a_length_limit_gets_blocks(recording):
    fake = _Recogniser()
    fake.max_audio_seconds = 60
    with _bounded_blocks():
        await transcribe_within_limit(fake, recording, "lv")
    assert max(fake.seconds) <= 60


@pytest.mark.asyncio
async def test_the_local_engine_takes_the_whole_recording_in_blocks(recording, monkeypatch):
    def pipe(_inputs, **_kwargs):
        return {"text": "words", "chunks": [{"text": "words", "timestamp": (1.0, 2.0)}]}

    monkeypatch.setattr(whisper_provider, "recorded_pipeline", lambda _loader, _language: (pipe, None))
    with _bounded_blocks():
        assert whisper_provider.WhisperProvider()._transcribe_blocking(recording, "en")


@pytest.mark.asyncio
async def test_knowledge_ingest_measures_and_transcribes_in_blocks(recording, monkeypatch):
    def pipe(_inputs, **_kwargs):
        return {"text": "quarterly report", "chunks": []}

    monkeypatch.setattr(chunked_transcription, "_load_model", AsyncMock(return_value=pipe))
    with _bounded_blocks():
        transcript, seconds = await chunked_transcription.transcribe_long_recording(recording, language="en")
    assert "quarterly report" in transcript.text and seconds == pytest.approx(_SECONDS)


class _Kaldi:
    """A recogniser that keeps nothing: a mock would hold every block it was handed."""

    def __init__(self, *_args):
        return None

    def AcceptWaveform(self, _block):
        return False

    def FinalResult(self):
        return '{"text": "word"}'


@pytest.mark.asyncio
async def test_vosk_is_given_a_long_recording_in_blocks(recording, monkeypatch):
    vosk = SimpleNamespace(KaldiRecognizer=_Kaldi, Model=object)
    monkeypatch.setitem(sys.modules, "vosk", vosk)
    provider = VoskProvider(model_path="unused", language="en")
    provider._model = object()
    monkeypatch.setattr(provider, "is_available", lambda: True)
    with _bounded_blocks():
        assert await transcribe_within_limit(provider, recording, "en")


def _answer(body: dict):
    response = AsyncMock()
    response.status = 200
    response.json = AsyncMock(return_value=body)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    return response


@pytest.mark.asyncio
async def test_deepgram_is_sent_the_recording_from_disk(recording, monkeypatch):
    from autobot_shared.http_client import get_http_client

    provider = DeepgramProvider()
    monkeypatch.setattr(provider, "_ready_key", AsyncMock(return_value="key"))
    sent = MagicMock(return_value=_answer({}))
    with patch.object(get_http_client(), "tracked_request", sent), _bounded_blocks():
        await provider.transcribe(recording, "en")
    assert sent.call_args.kwargs["data"].name == recording  # the open file, not its bytes


@pytest.mark.asyncio
async def test_assemblyai_is_sent_the_recording_from_disk(recording, monkeypatch):
    from autobot_shared.http_client import get_http_client

    provider = AssemblyAIProvider()
    monkeypatch.setattr(provider, "_ready_key", AsyncMock(return_value="key"))
    monkeypatch.setattr(provider, "_submit", AsyncMock(return_value="id"))
    monkeypatch.setattr(provider, "_poll", AsyncMock(return_value=[]))
    sent = MagicMock(return_value=_answer({"upload_url": "https://example.invalid/a"}))
    with patch.object(get_http_client(), "tracked_request", sent), _bounded_blocks():
        await provider.transcribe(recording, "en")
    assert sent.call_args.kwargs["data"].name == recording


def test_the_waveform_of_the_page_is_measured_in_blocks(recording):
    with _bounded_blocks():
        assert len(_generate_waveform(recording, 100)) == 100
