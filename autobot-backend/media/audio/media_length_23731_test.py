# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A media file has no length limit; what stops work is a stall or a full disk (#23731).

Long recordings here are a few hundred kilobytes: WAVs at 10 samples a second. The speech model is a fake.
"""

import asyncio
import io
import os
import shutil
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from media.audio import decode, disk_reserve, ffmpeg_service, recording_energy
from media.audio.disk_reserve import AudioTooLongError, DiskReserveError
from media.audio.ffmpeg_service import FFmpegService, FFmpegTimeoutError

_RATE = 10
#: Past every old limit: 600 s decode, 1000 s by decoded size, 6 h knowledge ingest.
_LONG_SECONDS = 6 * 3600 + 600
_PIECE_SECONDS = 600


def _wav_bytes(seconds: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(_RATE)
        wav.writeframes(b"\x00\x40" * (_RATE * seconds))
    return buffer.getvalue()


@pytest.fixture
def long_wav(tmp_path) -> str:
    path = tmp_path / "long.wav"
    path.write_bytes(_wav_bytes(_LONG_SECONDS))
    return str(path)


class _CopyingFfmpeg:
    """``extract_audio`` for inputs that already are mono 16-bit WAV."""

    async def extract_audio(self, input_path, output_path, **kwargs):
        assert kwargs.get("max_duration") is None, "a media file is never cut off"
        shutil.copyfile(input_path, output_path)
        return output_path


@pytest.fixture
def copying_ffmpeg():
    with (
        patch.object(recording_energy, "get_ffmpeg_service", return_value=_CopyingFfmpeg()),
        patch.object(decode, "get_ffmpeg_service", return_value=_CopyingFfmpeg()),
    ):
        yield


@pytest.fixture
def fake_model(monkeypatch):
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CHUNK_SECONDS", str(_PIECE_SECONDS))
    heard = []

    def model(_inputs, **_kwargs):
        heard.append(1)
        return {"text": "quarterly report", "chunks": [{"text": "quarterly report", "timestamp": (1.0, 2.0)}]}

    with patch("media.audio.pipeline.get_whisper_pipeline", return_value=model):
        yield heard


@pytest.fixture
def read_sizes(monkeypatch):
    """Every ``readframes`` request made, as (frames asked, sample rate)."""
    asked = []
    original = wave.Wave_read.readframes

    def readframes(self, frames):
        asked.append((frames, self.getframerate()))
        return original(self, frames)

    monkeypatch.setattr(wave.Wave_read, "readframes", readframes)
    return asked


def _bounded(read_sizes) -> bool:
    """No read asked for more than one piece (plus a short tail joined to it) of audio."""
    return bool(read_sizes) and all(frames <= (_PIECE_SECONDS + 2) * rate for frames, rate in read_sizes)


@pytest.mark.asyncio
async def test_knowledge_ingest_takes_a_recording_past_every_old_limit_in_bounded_blocks(
    long_wav, copying_ffmpeg, fake_model, read_sizes
):
    from knowledge.connectors.audio_connector import _transcribe_with_pipeline

    transcript = await _transcribe_with_pipeline(long_wav, "en", 120.0)

    assert transcript.text.count("quarterly report") == len(fake_model) >= _LONG_SECONDS // _PIECE_SECONDS
    assert _bounded(read_sizes)


@pytest.mark.asyncio
async def test_a_long_upload_stays_on_disk_and_is_removed_afterwards(copying_ffmpeg):
    async with decode.decoded_audio(_wav_bytes(_LONG_SECONDS)) as audio:
        assert isinstance(audio, str) and os.path.exists(audio)
    assert not os.path.exists(audio)


@pytest.mark.asyncio
async def test_a_short_clip_is_still_returned_as_samples(copying_ffmpeg):
    async with decode.decoded_audio(_wav_bytes(2)) as audio:
        assert isinstance(audio, np.ndarray)


@pytest.mark.asyncio
async def test_a_long_upload_is_transcribed_without_the_clip_timeout(copying_ffmpeg, fake_model, read_sizes):
    from multimodal_processor.models import MultiModalInput
    from multimodal_processor.processors import voice
    from multimodal_processor.types import ModalityType

    with (
        patch.object(voice, "_get_torch", return_value=MagicMock()),
        patch.object(voice.VoiceProcessor, "_load_models", lambda self: None),
        patch.object(voice, "whisper_device", return_value="cpu"),
    ):
        processor = voice.VoiceProcessor()
        processor.processing_timeout = 0.000001  # a total limit would end the run at once
        upload = MultiModalInput(
            input_id="long", modality_type=ModalityType.AUDIO, intent=None, data=_wav_bytes(_LONG_SECONDS)
        )
        result = await processor._process_input(upload)

    assert result["audio_duration_seconds"] == pytest.approx(_LONG_SECONDS)
    assert result["transcribed_text"].startswith("quarterly report")
    assert result["command_type"] == "unknown"
    assert _bounded(read_sizes)


def test_the_local_provider_takes_a_long_recording_piece_by_piece(tmp_path, monkeypatch, fake_model, read_sizes):
    from voice_processing.providers import whisper_provider

    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "60")
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CHUNK_SECONDS", "50")
    path = tmp_path / "meeting.wav"
    path.write_bytes(_wav_bytes(200))

    def pipe(_inputs, **_kwargs):
        return {"text": "words", "chunks": [{"text": "words", "timestamp": (1.0, 2.0)}]}

    monkeypatch.setattr(whisper_provider, "recorded_pipeline", lambda _loader: (pipe, None))
    segments = whisper_provider.WhisperProvider()._transcribe_blocking(str(path), "en")

    assert len(segments) >= 4
    assert segments[-1].start_time > 100  # on the recording's clock, not the piece's
    assert [s.start_time for s in segments] == sorted(s.start_time for s in segments)
    assert max(frames for frames, rate in read_sizes if rate == _RATE) < 200 * _RATE


def test_a_segment_without_an_end_keeps_its_start_and_ends_with_its_piece():
    from voice_processing.providers import whisper_provider

    chunks = [{"text": "one", "timestamp": (1.0, 4.0)}, {"text": "two", "timestamp": (25.0, None)}]
    heard = whisper_provider._segments_from(SimpleNamespace(chunks=chunks, language="en", text="one two"), "en")
    moved = whisper_provider._on_clock(heard, 600.0, 630.0)
    assert [(s.start_time, s.end_time) for s in moved] == [(601.0, 604.0), (625.0, 630.0)]


def test_a_last_word_without_an_end_lets_its_segment_end_with_the_piece():
    from voice_processing.providers import whisper_provider

    chunks = [{"text": " last", "timestamp": (27.0, 28.0)}, {"text": " word", "timestamp": (28.0, None)}]
    heard = whisper_provider._word_segments(SimpleNamespace(chunks=chunks, language="en", text="last word"), "en")
    (moved,) = whisper_provider._on_clock(heard, 600.0, 630.0)
    assert (moved.start_time, moved.end_time, len(moved.words)) == (627.0, 630.0, 2)


class _WritingProcess:
    """An ffmpeg stand-in that grows its output *steps* times, then exits (or hangs)."""

    def __init__(self, output: str, steps: int, hangs: bool = False):
        self.returncode = None
        self.killed = False
        self._output, self._steps, self._hangs = output, steps, hangs

    async def communicate(self):
        for _ in range(self._steps):
            with open(self._output, "ab") as fh:
                fh.write(b"\0" * 64)
            await asyncio.sleep(0.05)
        if self._hangs:
            await asyncio.Event().wait()
        self.returncode = 0
        return b"", b""

    def kill(self):
        self.killed = True

    async def wait(self):
        return -9


async def _extract(tmp_path, process) -> str:
    source = tmp_path / "in.wav"
    await asyncio.to_thread(source.write_bytes, b"RIFF")
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=process)):
        return await FFmpegService().extract_audio(str(source), str(tmp_path / "out.wav"))


@pytest.mark.asyncio
async def test_a_slow_ffmpeg_that_keeps_writing_outlives_the_stall_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(ffmpeg_service, "FFMPEG_STALL_SECONDS", 0.5)
    process = _WritingProcess(str(tmp_path / "out.wav"), steps=20)  # about a second in all
    assert await _extract(tmp_path, process) == str(tmp_path / "out.wav")
    assert not process.killed


@pytest.mark.asyncio
async def test_a_stalled_ffmpeg_is_killed_and_its_output_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(ffmpeg_service, "FFMPEG_STALL_SECONDS", 0.3)
    process = _WritingProcess(str(tmp_path / "out.wav"), steps=2, hangs=True)
    with pytest.raises(FFmpegTimeoutError, match="no progress"):
        await _extract(tmp_path, process)
    assert process.killed and not (tmp_path / "out.wav").exists()


@pytest.mark.asyncio
async def test_a_cancelled_decode_leaves_no_file_behind(tmp_path):
    out = tmp_path / "out.wav"
    process = _WritingProcess(str(out), steps=1, hangs=True)
    decoding = asyncio.ensure_future(_extract(tmp_path, process))
    while not out.exists() and not decoding.done():
        await asyncio.sleep(0.01)
    decoding.cancel()
    with pytest.raises(asyncio.CancelledError):
        await decoding
    assert process.killed and not out.exists()


@pytest.mark.asyncio
async def test_decoding_stops_as_soon_as_the_file_is_more_than_a_wav_can_hold(tmp_path, monkeypatch):
    monkeypatch.setattr(ffmpeg_service, "_WAV_MAX_BYTES", 10)
    monkeypatch.setattr(ffmpeg_service, "_POLL_SECONDS", 0.02)
    process = _WritingProcess(str(tmp_path / "out.wav"), steps=1, hangs=True)  # would never end by itself
    with pytest.raises(AudioTooLongError):
        await _extract(tmp_path, process)
    assert process.killed


def _free(*amounts: int):
    """``disk_usage`` answering each of *amounts* in turn, then the last one for good."""
    left = list(amounts)
    return lambda _path: SimpleNamespace(free=left.pop(0) if len(left) > 1 else left[0])


@pytest.mark.asyncio
async def test_decoding_stops_with_a_clear_message_when_the_reserve_is_reached(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "1048576")
    monkeypatch.setattr(ffmpeg_service, "_POLL_SECONDS", 0.02)
    monkeypatch.setattr(disk_reserve.shutil, "disk_usage", _free(10**9, 10**9, 1000))
    process = _WritingProcess(str(tmp_path / "out.wav"), steps=2, hangs=True)
    with pytest.raises(DiskReserveError, match="1 MB is kept free"):
        await _extract(tmp_path, process)
    assert process.killed and not (tmp_path / "out.wav").exists()


@pytest.mark.asyncio
async def test_decoding_does_not_start_on_a_disk_already_at_the_reserve(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_reserve.shutil, "disk_usage", _free(0))
    source = tmp_path / "in.wav"
    await asyncio.to_thread(source.write_bytes, b"RIFF")
    spawn = AsyncMock()
    with patch("asyncio.create_subprocess_exec", spawn), pytest.raises(DiskReserveError):
        await FFmpegService().extract_audio(str(source), str(tmp_path / "out.wav"))
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_a_full_disk_is_not_reported_as_an_unreadable_recording(long_wav, tmp_path, monkeypatch):
    monkeypatch.setattr(disk_reserve.shutil, "disk_usage", _free(0))
    with pytest.raises(DiskReserveError):
        await recording_energy.decode_and_measure(long_wav, str(tmp_path))
    with pytest.raises(DiskReserveError):
        async with decode.decoded_audio(_wav_bytes(_LONG_SECONDS)):
            pass


@pytest.mark.asyncio
async def test_a_long_upload_to_voice_transcribe_is_pieced_however_short_the_clip_limits(
    copying_ffmpeg, fake_model, read_sizes
):
    from api import voice

    with patch.object(voice, "_load_and_transcribe", side_effect=AssertionError("taken whole")):
        result = await voice._transcribe_with_whisper(_wav_bytes(_LONG_SECONDS), "audio/wav", "en")

    assert result["text"].count("quarterly report") == len(fake_model) >= _LONG_SECONDS // _PIECE_SECONDS
    assert result["confidence"] == 0.9
    assert _bounded(read_sizes)


@pytest.mark.asyncio
async def test_a_short_upload_to_voice_transcribe_is_taken_whole_as_before():
    from api import voice

    whole = {"text": "hello", "language": "unknown", "confidence": 0.9}
    with (
        patch.object(voice, "_load_and_transcribe", return_value=whole),
        patch.object(decode, "get_ffmpeg_service", side_effect=AssertionError("decoded twice")),
    ):
        assert await voice._transcribe_with_whisper(_wav_bytes(2), "audio/wav", "") == whole


@pytest.mark.asyncio
async def test_a_stalled_decode_on_voice_transcribe_is_not_handed_to_the_model_whole():
    from api import voice

    ffmpeg = MagicMock(extract_audio=AsyncMock(side_effect=FFmpegTimeoutError("no progress")))
    with (
        patch.object(voice, "_load_and_transcribe", side_effect=AssertionError("taken whole")),
        patch.object(decode, "get_ffmpeg_service", return_value=ffmpeg),
        pytest.raises(voice.TranscriptionFailed, match="stopped making progress") as refused,
    ):
        await voice._transcribe_with_whisper(_wav_bytes(_LONG_SECONDS), "audio/wav", "en")
    assert refused.value.status_code == 504


def test_a_quiet_codec_does_not_pass_a_long_recording_as_a_clip():
    header = b"\x1a\x45\xdf\xa3"
    assert decode.may_exceed_clip_limit(header + bytes(20 * 60 * 6000 // 8))  # 20 minutes at 6 kbit/s
    assert not decode.may_exceed_clip_limit(header + bytes(30 * 32000 // 8))  # half a minute at 32 kbit/s


_TOO_LONG = "longer than can be decoded into one file \\(about 37 hours\\)"


@pytest.fixture
def tiny_wav_limit(monkeypatch):
    """Any decoded file is over what "one WAV" holds; ffmpeg is a process that writes it."""
    monkeypatch.setattr(ffmpeg_service, "_WAV_MAX_BYTES", 10)

    async def spawn(*argv, **_kwargs):
        return _WritingProcess(argv[-1], steps=1)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)


@pytest.mark.asyncio
async def test_too_long_a_recording_is_said_plainly_on_the_knowledge_route(long_wav, tmp_path, tiny_wav_limit):
    from fastapi import HTTPException

    from api.knowledge_audio import fetch_transcript

    connector = SimpleNamespace(fetch_content=lambda _id: recording_energy.decode_and_measure(long_wav, str(tmp_path)))
    with pytest.raises(HTTPException, match=_TOO_LONG) as refused:
        await fetch_transcript(connector, "id")
    assert refused.value.status_code == 422


@pytest.mark.asyncio
async def test_too_long_a_recording_is_said_plainly_on_the_multimodal_route(tiny_wav_limit):
    from fastapi import HTTPException

    from api.multimodal_outcome import raise_if_failed
    from multimodal_processor.models import MultiModalInput
    from multimodal_processor.processors import voice
    from multimodal_processor.types import ModalityType

    with (
        patch.object(voice, "_get_torch", return_value=MagicMock()),
        patch.object(voice.VoiceProcessor, "_load_models", lambda self: None),
    ):
        processor = voice.VoiceProcessor()
        processor.enabled = True
        upload = MultiModalInput(
            input_id="t", modality_type=ModalityType.AUDIO, intent=None, data=_wav_bytes(_LONG_SECONDS)
        )
        result = await processor.process(upload)

    with pytest.raises(HTTPException, match=_TOO_LONG):
        raise_if_failed(result, "process")


def test_too_long_a_recording_is_the_stored_reason_of_a_transcriber_run():
    from transcriber.orchestrator import _failure_reason

    assert "about 37 hours" in _failure_reason(AudioTooLongError())
