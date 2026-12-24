# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Long recordings are transcribed piece by piece (#23678). A fake model runs behind the real Whisper lock."""

import asyncio
import threading
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from media.audio import pipeline
from media.audio.chunked_transcription import holds_speech, plan_pieces, transcribe_in_pieces
from media.audio.recording_energy import AudioEnergy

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
async def test_a_model_that_does_not_load_in_time_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_MODEL_LOAD_SECONDS", "0.2")
    release = threading.Event()
    path, energy = _recording(tmp_path / "a.wav", [0.5] * 5)
    with patch("media.audio.pipeline.get_whisper_pipeline", side_effect=lambda: release.wait(5)):
        answer = await transcribe_in_pieces(path, energy, language="en", piece_timeout=1.0, keep=lambda t, r: t)
        assert answer is None and not pipeline._whisper_inference_lock.locked()
        release.set()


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
        heard.append(Path(inputs).exists())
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
    heard = []
    with pipeline._whisper_inference_lock:
        with pytest.raises(asyncio.TimeoutError):
            await _transcribe(_recording(tmp_path / "a.wav", [0.5] * 5), lambda inputs, **_k: heard.append(inputs))
    await asyncio.sleep(0.2)
    assert heard == []
