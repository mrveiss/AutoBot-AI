# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24558: a live turn waits for at most one piece of a longer recording. A fake model behind the real turn order."""

import io
import threading
import wave
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from media.audio import chunked_transcription, engine_turns, pipeline

_RATE = 16000
_WAIT = 10


@pytest.fixture()
def arrived(monkeypatch):
    """A fresh engine; the semaphore is released once for every call that starts to wait for it."""
    monkeypatch.setattr(pipeline, "_whisper_inference_lock", threading.Lock())
    monkeypatch.setattr(pipeline, "_holder_deadline", None)
    monkeypatch.setattr(pipeline, "_POLL_SECONDS", 0.02)
    monkeypatch.setattr(engine_turns, "_passed", 0)
    monkeypatch.setattr(engine_turns, "_last_piece", 0)
    seen, count = threading.Semaphore(0), engine_turns._waiting

    def counted(piece, change):
        count(piece, change)
        if change > 0:
            seen.release()

    monkeypatch.setattr(engine_turns, "_waiting", counted)
    return seen


def _short_pieces(monkeypatch):
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CHUNK_SECONDS", "1")
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "0.3")


def _tone(seconds: float) -> np.ndarray:
    return np.full(int(_RATE * seconds), 0.25, dtype=np.float32)


def _call(name: str, order: list, *, piece: bool = False) -> None:
    """One engine call that notes *name* when it has the engine."""

    def model(*_args, **_kwargs):
        order.append(name)
        return {"text": name}

    if piece:
        with engine_turns.as_piece():
            pipeline._call_pipe(model, "clip", timestamps=False, generate_kwargs=None)
    else:
        pipeline._call_pipe(model, "clip", timestamps=False, generate_kwargs=None)


def test_a_live_turn_waits_for_one_piece_of_an_upload_and_goes_before_the_next(arrived, monkeypatch):
    _short_pieces(monkeypatch)
    order, inside, release = [], threading.Event(), threading.Event()

    def model(inputs, **_kwargs):
        order.append("piece" if len(inputs["raw"]) > _RATE // 2 else "live")
        inside.set()
        release.wait(_WAIT)
        return {"text": "words"}

    with ThreadPoolExecutor(2) as pool:
        upload = pool.submit(pipeline.transcribe_array, model, _tone(3), _RATE)
        assert inside.wait(_WAIT) and arrived.acquire(timeout=_WAIT)
        live = pool.submit(pipeline.transcribe_array, model, _tone(0.1), _RATE)
        assert arrived.acquire(timeout=_WAIT)
        release.set()
        assert live.result(_WAIT).text == "words" and upload.result(_WAIT)

    assert order[:2] == ["piece", "live"]
    assert order.count("live") == 1 and order.count("piece") == len(order) - 1 >= 3


def test_live_turns_cannot_hold_a_piece_back_for_ever(arrived, monkeypatch):
    monkeypatch.setenv("AUTOBOT_WHISPER_TURNS_BEFORE_PIECE", "2")
    order = []
    pipeline._whisper_inference_lock.acquire()
    with ThreadPoolExecutor(5) as pool:
        calls = [pool.submit(_call, "piece", order, piece=True)]
        calls += [pool.submit(_call, "live", order) for _ in range(4)]
        assert all(arrived.acquire(timeout=_WAIT) for _ in calls)
        engine_turns.give_back(pipeline._whisper_inference_lock)
        for call in calls:
            call.result(_WAIT)
    assert order == ["live", "live", "piece", "live", "live"]


def test_two_recordings_take_the_engine_in_turn(arrived):
    order, inside, release = [], threading.Event(), threading.Event()

    def first_recording():
        def model(*_args, **_kwargs):
            order.append("first")
            inside.set()
            release.wait(_WAIT)
            return {"text": "first"}

        for _ in range(2):
            with engine_turns.as_piece():
                pipeline._call_pipe(model, "clip", timestamps=False, generate_kwargs=None)

    with ThreadPoolExecutor(2) as pool:
        one = pool.submit(first_recording)
        assert inside.wait(_WAIT) and arrived.acquire(timeout=_WAIT)
        two = pool.submit(_call, "second", order, piece=True)
        assert arrived.acquire(timeout=_WAIT)
        release.set()
        one.result(_WAIT)
        two.result(_WAIT)
    assert order == ["first", "second", "first"]


def test_callers_that_give_up_on_a_hung_engine_leave_no_place_in_the_line(arrived, monkeypatch):
    pipeline._whisper_inference_lock.acquire()
    monkeypatch.setattr(pipeline, "_holder_deadline", 0.0)
    for piece in (False, True):
        with pytest.raises(pipeline.TranscriptionEngineHung):
            _call("never", [], piece=piece)
    assert (engine_turns._others, engine_turns._pieces) == (0, 0)


@pytest.mark.usefixtures("arrived")
@pytest.mark.parametrize("seconds", [0.5, 1.0, 1.4])
def test_audio_of_one_piece_or_its_short_tail_is_one_call(monkeypatch, seconds):
    _short_pieces(monkeypatch)
    heard = []

    def model(inputs, **_kwargs):
        heard.append((len(inputs["raw"]), engine_turns._is_piece.get()))
        return {"text": "clip"}

    assert pipeline.transcribe_array(model, _tone(seconds), _RATE).text == "clip"
    assert heard == [(int(_RATE * seconds), False)]


def _upload(seconds: int, quiet_at: tuple[int, ...]) -> bytes:
    samples = np.full(_RATE * seconds, 8000, dtype="<i2")
    for second in quiet_at:
        samples[_RATE * second : _RATE * second + _RATE // 10] = 0
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(_RATE)
        out.writeframes(samples.tobytes())
    return buffer.getvalue()


@pytest.mark.usefixtures("arrived")
def test_a_90_second_upload_is_joined_with_its_times_on_the_recordings_clock():
    heard = []

    def model(inputs, *, return_timestamps, **_kwargs):
        heard.append((len(inputs["raw"]) / _RATE, return_timestamps))
        word = f"part{len(heard)}"
        return {"text": word, "language": "lv", "chunks": [{"text": word, "timestamp": (1.0, None)}]}

    result = pipeline.transcribe_bytes(model, _upload(90, (29, 58, 86)), mime="audio/wav")

    assert heard == [(29.0, True), (29.0, True), (28.0, True), (4.0, True)]
    assert (result.text, result.language) == ("part1 part2 part3 part4", "lv")
    assert [chunk["timestamp"] for chunk in result.chunks] == [(1.0, 29.0), (30.0, 58.0), (59.0, 86.0), (87.0, 90.0)]


@pytest.mark.usefixtures("arrived")
def test_only_a_piece_without_any_sound_is_left_out(monkeypatch):
    """Speech recorded below the silence floor is heard, as it is in one call."""
    _short_pieces(monkeypatch)
    low = np.full(_RATE, chunked_transcription.SILENCE_RMS_THRESHOLD / 2, dtype=np.float32)
    heard = []

    def model(inputs, **_kwargs):
        heard.append(float(np.abs(inputs["raw"]).max()))
        return {"text": "quiet"}

    samples = np.concatenate([low, np.zeros(4 * _RATE, dtype=np.float32), low])
    assert pipeline.transcribe_array(model, samples, _RATE).text.split() == ["quiet"] * len(heard)
    assert len(heard) >= 2 and min(heard) > 0


@pytest.mark.usefixtures("arrived")
def test_the_pieces_of_a_recording_on_disk_are_marked_as_pieces(monkeypatch, tmp_path):
    _short_pieces(monkeypatch)
    path = tmp_path / "talk.wav"
    path.write_bytes(_upload(3, ()))
    marked = []

    def model(*_args, **_kwargs):
        marked.append(engine_turns._is_piece.get())
        return {"text": "words"}

    chunked_transcription.in_pieces(str(path), lambda samples: pipeline.transcribe_array(model, samples, _RATE))
    chunked_transcription._run_piece(model, str(path), (0.0, 1.0), "en", threading.Event(), lambda: None)
    assert len(marked) >= 4 and all(marked)
