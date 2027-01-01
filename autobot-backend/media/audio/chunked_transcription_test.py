# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Long recordings are transcribed piece by piece (#23678). A fake model runs behind the real Whisper lock.

Also here, for the same recordings: container detection and measuring, and playback on the host's own device.
"""

import asyncio
import importlib.util
import sys
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from media.audio import chunked_transcription, pipeline, playback
from media.audio.chunked_transcription import holds_speech, plan_pieces, transcribe_in_pieces
from media.audio.decode import sniff_suffix
from media.audio.ffmpeg_service import FFmpegTimeoutError
from media.audio.playback import play_audio
from media.audio.recording_energy import (
    AudioEnergy,
    UnmeasurableAudioError,
    _with_matching_suffix,
    decode_and_measure,
    measure_wav_levels,
)

_RATE = 16000
_WINDOW = 0.1


@pytest.fixture(autouse=True)
def _short_pieces(monkeypatch):
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CHUNK_SECONDS", "1")
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "0.3")


def _recording(path: Path, levels: list[float]) -> tuple[str, AudioEnergy]:
    """A WAV holding one square-wave window per entry of *levels*, and its energy."""
    window = int(_RATE * _WINDOW)
    signs = np.where(np.arange(window) % 2, 1.0, -1.0)
    pcm = np.concatenate([(signs * level * 32767).astype("<i2") for level in levels])
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(_RATE)
        out.writeframes(pcm.tobytes())
    return str(path), AudioEnergy(np.array(levels), _WINDOW, len(levels) * _WINDOW)


async def _transcribe(recording, model, timeout: float = 5.0, keep=lambda text, rms: text):
    path, energy = recording
    with patch("media.audio.pipeline.get_whisper_pipeline", return_value=model):
        return await transcribe_in_pieces(path, energy, language="en", piece_timeout=timeout, keep=keep)


def test_pieces_are_cut_at_the_quietest_window_and_cover_everything():
    levels = [0.5] * 30
    levels[8] = levels[16] = 0.0
    pieces = plan_pieces(AudioEnergy(np.array(levels), _WINDOW, 3.0))
    assert pieces[:2] == [(0, 8), (8, 16)]
    assert [first for first, _ in pieces[1:]] == [last for _, last in pieces[:-1]]
    assert pieces[-1][1] == 30 and all(last - first <= 10 for first, last in pieces)


def test_a_short_tail_joins_the_piece_before_it():
    assert plan_pieces(AudioEnergy(np.full(25, 0.5), _WINDOW, 2.5)) == [(0, 7), (7, 14), (14, 25)]


def test_a_search_as_wide_as_a_piece_still_gives_pieces_of_half_the_size(monkeypatch):
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "5")
    pieces = plan_pieces(AudioEnergy(np.full(100, 0.5), _WINDOW, 10.0))
    assert min(last - first for first, last in pieces) >= 5
    assert (pieces[0][0], pieces[-1][1]) == (0, 100)


def test_only_audio_below_the_floor_is_left_out():
    assert not holds_speech(np.zeros(300))
    assert holds_speech(np.full(300, 0.02))


@pytest.mark.asyncio
async def test_stretches_without_speech_are_reported_and_joined(tmp_path):
    levels = [0.5] * 8 + [0.0] * 30 + [0.5] * 8
    answer = await _transcribe(_recording(tmp_path / "a.wav", levels), lambda inputs, **_k: {"text": "words"})
    assert len(answer.no_speech) == 1
    assert answer.no_speech_text().startswith("0:0") and "-0:0" in answer.no_speech_text()


@pytest.mark.asyncio
async def test_a_model_whose_load_stalls_is_unavailable(tmp_path):
    path, energy = _recording(tmp_path / "a.wav", [0.5] * 5)
    stalled = AsyncMock(side_effect=pipeline.SpeechModelStalledError())
    with patch("media.audio.chunked_transcription.load_model_for_recording", stalled):
        answer = await transcribe_in_pieces(path, energy, language="en", piece_timeout=1.0, keep=lambda t, r: t)
    assert answer is None and not pipeline._whisper_inference_lock.locked()


@pytest.mark.asyncio
async def test_a_click_in_silence_sends_only_its_own_piece_to_the_model(tmp_path):
    heard = []

    def model(inputs, **_kwargs):
        heard.append(inputs)
        return {"text": "click"}

    levels = [0.0] * 60
    levels[25] = 0.5
    assert (await _transcribe(_recording(tmp_path / "a.wav", levels), model)).text == "click"
    assert len(heard) == 1


@pytest.mark.asyncio
async def test_each_piece_is_filtered_with_its_own_level(tmp_path):
    seen = []
    answer = await _transcribe(
        _recording(tmp_path / "a.wav", [0.5] * 8 + [0.1] * 8),
        lambda inputs, **_kwargs: {"text": "words"},
        keep=lambda text, rms: seen.append(round(rms, 1)) or "",
    )
    assert answer.text == "" and seen[0] == 0.5 and seen[-1] == 0.1


@pytest.mark.asyncio
async def test_waiting_for_the_model_does_not_count_against_the_piece(tmp_path):
    pipeline._whisper_inference_lock.acquire()
    timer = threading.Timer(0.6, pipeline._whisper_inference_lock.release)
    timer.start()
    try:
        answer = await _transcribe(
            _recording(tmp_path / "a.wav", [0.5] * 5), lambda inputs, **_k: {"text": "late"}, timeout=0.3
        )
    finally:
        timer.join()
    assert answer.text == "late"


@pytest.mark.asyncio
async def test_an_overrunning_piece_stops_the_rest_and_keeps_its_audio(tmp_path):
    release, finished, heard = threading.Event(), threading.Event(), []

    def model(inputs, **_kwargs):
        heard.append(inputs)
        release.wait(5)
        heard.append(bool(inputs["raw"].size))
        finished.set()
        return {"text": "too late"}

    with pytest.raises(asyncio.TimeoutError):
        await _transcribe(_recording(tmp_path / "a.wav", [0.5] * 30), model, timeout=0.2)
    release.set()
    assert await asyncio.to_thread(finished.wait, 5)
    assert len(heard) == 2 and heard[1] is True


@pytest.mark.asyncio
async def test_a_piece_abandoned_while_queued_never_reaches_the_model(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_LOCK_WAIT_SECONDS", "0.2")
    heard, endings, ended = [], [], threading.Event()
    run_piece = chunked_transcription._run_piece

    def watched(*args):
        try:
            return run_piece(*args)
        except BaseException as exc:
            endings.append(type(exc))
            raise
        finally:
            ended.set()

    monkeypatch.setattr(chunked_transcription, "_run_piece", watched)
    with pipeline._whisper_inference_lock:
        with pytest.raises(asyncio.TimeoutError):
            await _transcribe(_recording(tmp_path / "a.wav", [0.5] * 5), lambda inputs, **_k: heard.append(inputs))
    assert await asyncio.to_thread(ended.wait, 5)
    assert endings == [chunked_transcription._Abandoned]
    assert heard == []


@pytest.mark.parametrize(
    ("head", "suffix"),
    [
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", ".wav"),
        (b"RIFF\x00\x00\x00\x00AVI LIST", ".avi"),
        (b"\xff\xf3\x90\x00", ".mp3"),
        (b"\xff\xf2\x90\x00", ".mp3"),
        (b"\xff\xfa\x90\x00", ".mp3"),
    ],
)
def test_the_signature_is_recognised(head, suffix):
    assert sniff_suffix(head) == suffix


def test_a_riff_file_that_is_neither_audio_nor_video_is_refused():
    with pytest.raises(ValueError):
        sniff_suffix(b"RIFF\x00\x00\x00\x00WEBPVP8 ")


@pytest.mark.parametrize(
    ("name", "head", "expected"),
    [
        ("talk.wav", b"ID3\x03", ".mp3"),
        ("talk.mp3", b"RIFF\x00\x00\x00\x00WAVE", ".wav"),
        ("talk.mp4", b"\x00\x00\x00\x20ftypisom", ".mp4"),
        ("talk.mkv", b"\x1a\x45\xdf\xa3", ".mkv"),
        ("talk.mp3", b"\xff\xf1\x50\x80", ".mp3"),
        ("talk.flac", b"ID3\x03\x00\x00\x00\x00\x00\x02xxfLaC", ".flac"),
        ("talk.flac", b"ID3\x03\x00\x00\x00\x00\x00\x02xx\xff\xfb\x90\x00", ".mp3"),
        ("talk.flac", b"ID3\x03\x00\x00\x00\x00\x00\x02xx\x00\x00", ".flac"),
    ],
)
def test_content_beats_a_wrong_extension_and_keeps_a_right_one(tmp_path, name, head, expected):
    source = tmp_path / name
    source.write_bytes(head)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    assert Path(_with_matching_suffix(str(source), str(work_dir))).suffix == expected


def test_a_window_setting_of_zero_measures_single_samples(tmp_path):
    path = str(tmp_path / "a.wav")
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\x00\x40" * 160)
    with patch("voice_processing.hallucination_filter.PEAK_WINDOW_MS", 0):
        energy = measure_wav_levels(path)
    assert energy.window_seconds == 1 / 16000 and len(energy.levels) == 160


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (FFmpegTimeoutError("FFmpeg extraction timed out after 300s"), TimeoutError),
        (RuntimeError("FFmpeg extraction failed: bad data"), UnmeasurableAudioError),
    ],
)
async def test_a_decode_that_runs_out_of_time_is_not_blamed_on_the_recording(tmp_path, failure, expected):
    source = tmp_path / "a.wav"
    await asyncio.to_thread(source.write_bytes, b"RIFF\x00\x00\x00\x00WAVEfmt ")
    with patch("media.audio.recording_energy.get_ffmpeg_service") as service:
        service.return_value.extract_audio = AsyncMock(side_effect=failure)
        with pytest.raises(expected) as caught:
            await decode_and_measure(str(source), str(tmp_path))
    if expected is UnmeasurableAudioError:  # the message is stored and served: no paths or ffmpeg output
        assert str(caught.value) == "Could not decode the recording to check it for silence"


def test_a_second_playback_waits_for_the_first_to_finish():
    """The shared stream stops the running audio on a new ``play``, so ``play`` must never come before ``wait``."""
    calls: list[str] = []
    first_waits, second_called = threading.Event(), threading.Event()

    def wait() -> None:
        first_waits.set()
        second_called.wait(0.3)  # time for the other call to interrupt, when nothing stops it
        calls.append("finished")

    device = MagicMock()
    device.play.side_effect = lambda *_: (calls.append("play"), len(calls) > 1 and second_called.set())
    device.wait.side_effect = wait
    reader = MagicMock(**{"read.return_value": ([0.0], 16000)})
    with patch.dict(sys.modules, {"sounddevice": device, "soundfile": reader}), ThreadPoolExecutor(2) as pool:
        first = pool.submit(play_audio, b"a")
        assert first_waits.wait(5)
        second = pool.submit(play_audio, b"b")
        assert first.result(5) and second.result(5)
    assert calls == ["play", "finished", "play", "finished"]


def test_a_playback_that_cannot_get_the_device_reports_busy_and_plays_nothing(monkeypatch):
    monkeypatch.setattr(playback, "_PLAYBACK_WAIT_SECONDS", 0.01)
    device = MagicMock()
    reader = MagicMock(**{"read.return_value": ([0.0], 16000)})
    with patch.dict(sys.modules, {"sounddevice": device, "soundfile": reader}), playback._playing:
        assert play_audio(b"a") is None
    device.play.assert_not_called()


def test_a_failed_playback_frees_the_device():
    device = MagicMock()
    device.play.side_effect = RuntimeError("no device")
    reader = MagicMock(**{"read.return_value": ([0.0], 16000)})
    with patch.dict(sys.modules, {"sounddevice": device, "soundfile": reader}):
        assert play_audio(b"a") is False
    assert not playback._playing.locked()


@pytest.mark.parametrize("raw", ["inf", "nan", "-1", "0"])
def test_a_wait_setting_that_is_not_a_positive_finite_number_means_the_default(monkeypatch, raw):
    monkeypatch.setenv("AUTOBOT_PLAYBACK_WAIT_SECONDS", raw)
    spec = importlib.util.spec_from_file_location("playback_read_again", playback.__file__)
    read_again = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(read_again)
    assert read_again._PLAYBACK_WAIT_SECONDS == 60.0


@pytest.mark.parametrize("windows", [25, 31, 40, 101], ids=lambda count: f"{count} windows")
def test_no_piece_is_longer_than_what_may_be_decoded_whole(monkeypatch, windows):
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "0.5")  # under the piece length of 1 s
    pieces = plan_pieces(AudioEnergy(np.full(windows, 0.5), _WINDOW, windows * _WINDOW))
    assert max(last - first for first, last in pieces) <= 5
    assert [first for first, _ in pieces] == [0] + [last for _, last in pieces[:-1]] and pieces[-1][1] == windows


def test_a_decode_limit_without_end_leaves_the_piece_length(monkeypatch):
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "inf")
    pieces = plan_pieces(AudioEnergy(np.full(35, 0.5), _WINDOW, 35 * _WINDOW))
    assert len(pieces) > 1 and pieces[-1][1] == 35


def test_a_short_tail_stays_apart_when_joining_it_would_pass_the_limit(monkeypatch):
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "1")  # as long as a piece: no room for a tail
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "0")
    assert plan_pieces(AudioEnergy(np.full(22, 0.5), _WINDOW, 2.2)) == [(0, 9), (9, 18), (18, 22)]


@pytest.mark.asyncio
async def test_the_time_allowed_per_piece_follows_the_length_used(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "0.5")
    path, _energy = _recording(tmp_path / "talk.wav", [0.5] * 10)
    asked = []

    async def heard(_path, _energy, **kwargs):
        asked.append(kwargs["piece_timeout"])
        return chunked_transcription.PieceTranscript("words")

    monkeypatch.setattr(chunked_transcription, "transcribe_in_pieces", heard)
    await chunked_transcription.transcribe_long_recording(path, language="en")
    assert asked == [pipeline.inference_budget_seconds(0.5)]


@pytest.mark.asyncio
async def test_text_dropped_from_a_long_recording_is_not_logged(tmp_path, caplog):
    path, _energy = await asyncio.to_thread(_recording, tmp_path / "talk.wav", [0.5] * 10)
    model = MagicMock(return_value={"text": "Subtitles by the Amara.org community", "chunks": []})
    caplog.set_level("INFO")

    with patch.object(chunked_transcription, "_load_model", AsyncMock(return_value=model)):
        transcript, _seconds = await chunked_transcription.transcribe_long_recording(path, language="en")

    assert transcript.text == "" and "discarded transcript" in caplog.text
    assert "Amara" not in caplog.text
