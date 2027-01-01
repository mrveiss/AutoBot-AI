# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Utterances found in audio that is still arriving (#22986).

The model is a stand-in that calls a loud window speech, so these tests make no claim about how well speech is
heard; the one with the real model gives it silence only.
"""

import threading

import numpy as np
import pytest

from voice_processing import speech_stream
from voice_processing.speech_stream import SPEECH_CANCEL, SPEECH_END, SPEECH_START, SpeechSegmenter

WINDOW_MS = 32
SILENCE_MS = 640  # 20 windows


class _LoudIsSpeech:
    def __init__(self) -> None:
        self.windows = self.resets = 0

    def __call__(self, window: np.ndarray) -> float:
        assert window.shape == (speech_stream.WINDOW_SAMPLES,) and window.dtype == np.float32
        self.windows += 1
        return float(np.abs(window).mean() > 0.1)

    def reset(self) -> None:
        self.resets += 1


def _loud(windows: int) -> bytes:
    return np.full(windows * speech_stream.WINDOW_SAMPLES, 8000, dtype="<i2").tobytes()


def _quiet(windows: int) -> bytes:
    return bytes(windows * speech_stream.WINDOW_SAMPLES * 2)


def _segmenter(silence_ms: int = SILENCE_MS) -> SpeechSegmenter:
    return SpeechSegmenter(_LoudIsSpeech(), silence_ms)


def _kinds(events) -> list:
    return [(event.kind, event.utterance) for event in events]


def test_an_utterance_ends_after_the_silence_and_not_before():
    segmenter = _segmenter()
    assert _kinds(segmenter.feed(_loud(10))) == [(SPEECH_START, 1)]
    assert segmenter.feed(_quiet(19)) == [] and segmenter.utterance == 1
    assert _kinds(segmenter.feed(_quiet(1))) == [(SPEECH_END, 1)]
    assert segmenter.utterance is None


def test_speech_that_goes_on_starts_the_silence_over():
    segmenter = _segmenter()
    segmenter.feed(_loud(10) + _quiet(19) + _loud(1))
    assert segmenter.feed(_quiet(19)) == []


def test_audio_before_the_speech_is_kept_as_its_lead_in():
    segmenter = _segmenter()
    [_, end] = segmenter.feed(_quiet(100) + _loud(10) + _quiet(20))
    lead_in = -(-speech_stream.PRE_ROLL_MS // WINDOW_MS)
    assert end.audio == _quiet(lead_in) + _loud(10) + _quiet(20)


def test_too_little_speech_is_called_off():
    segmenter = _segmenter()
    assert _kinds(segmenter.feed(_loud(2) + _quiet(20))) == [(SPEECH_START, 1), (SPEECH_CANCEL, 1)]


def test_frames_need_not_fit_the_window():
    segmenter = _segmenter()
    audio = _loud(10) + _quiet(20)
    events = [event for at in range(0, len(audio), 3200) for event in segmenter.feed(audio[at : at + 3200])]
    assert _kinds(events) == [(SPEECH_START, 1), (SPEECH_END, 1)]


def test_a_long_utterance_is_cut_and_the_next_one_starts_at_once(monkeypatch):
    monkeypatch.setattr(speech_stream, "MAX_UTTERANCE_SECONDS", 1)
    segmenter = _segmenter()
    events = segmenter.feed(_loud(40))
    assert _kinds(events) == [(SPEECH_START, 1), (SPEECH_END, 1), (SPEECH_START, 2)]
    assert events[1].cut and len(events[1].audio) <= speech_stream.PCM_BYTES_PER_SECOND
    [end] = segmenter.feed(_quiet(20))
    assert (end.kind, end.cut) == (SPEECH_END, False)


def test_stop_ends_the_utterance_with_its_last_part():
    segmenter = _segmenter()
    segmenter.feed(_loud(10) + _loud(1)[:100])
    [end] = segmenter.flush()
    assert (end.kind, end.audio) == (SPEECH_END, _loud(10) + _loud(1)[:100])
    assert segmenter.flush() == []


def test_reset_drops_the_utterance_and_the_model_state():
    model = _LoudIsSpeech()
    segmenter = SpeechSegmenter(model, SILENCE_MS)
    segmenter.feed(_loud(10))
    assert _kinds(segmenter.reset()) == [(SPEECH_CANCEL, 1)]
    assert (segmenter.utterance, segmenter.audio(), model.resets) == (None, b"", 1)


def test_two_streams_keep_their_own_state():
    first, second = _segmenter(), _segmenter()
    first.feed(_loud(10))
    assert second.feed(_quiet(30)) == [] and second.utterance is None
    assert _kinds(first.feed(_quiet(20))) == [(SPEECH_END, 1)]


@pytest.mark.parametrize(("asked", "used"), [(None, 800), (0, 500), (1200, 1200), (60_000, 3000)])
def test_the_silence_is_held_to_its_range(asked, used):
    assert speech_stream.clamp_silence_ms(asked) == used


@pytest.mark.asyncio
async def test_the_real_model_finds_nothing_in_silence():
    segmenter = await speech_stream.open_live_segmenter(None)
    assert await segmenter.hear(bytes(speech_stream.PCM_BYTES_PER_SECOND * 2)) == []


@pytest.mark.asyncio
async def test_a_model_is_not_loaded_on_a_thread_that_hears_other_streams(monkeypatch):
    loaded_on = []
    load = lambda: loaded_on.append(threading.current_thread().name)  # noqa: E731
    monkeypatch.setattr(speech_stream.speech_detection, "new_speech_model", load)
    await speech_stream.open_live_segmenter(None)
    [name] = loaded_on
    assert name.startswith("speech-model-load")
