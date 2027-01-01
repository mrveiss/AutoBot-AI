# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A recording that does not fit in memory is separated in windows and each person keeps one label (#23944).

No model and no real audio: every sample of the synthetic WAV holds the second it belongs to, so the fake
pipeline knows which audio it was given, and its voices are invented vectors. Memory is set so that one window
fits and a recording of 900 seconds or more does not: its first call is the whole run, which is refused.
"""

import asyncio
import errno
import math
import sys
import threading
import wave
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from media.audio import diarization_service, separation_memory, speaker_windows
from media.audio.diarization_loader import REASON_ERROR, REASON_MEMORY, SeparationError
from media.audio.speaker_windows import Heard, WindowOutput, combine, link_speakers, match_overlap, plan_windows
from transcriber.draft import run_separation
from transcriber.turns import overlap_regions

_RATE = 10  # frames a second: nothing here depends on the sample rate
_WINDOW, _OVERLAP = 600, 120  # windows start every 480 s; 2400 s gives five, cut at 540, 1020, 1500 and 1920
_TIGHT, _AMPLE = 5 * 2**20, 2**34  # bytes of memory: one stretch a second, 8 * seconds**2 bytes needed


def _voice(distance: float) -> np.ndarray:
    """A voice at cosine *distance* from the first one."""
    return np.array([1.0 - distance, math.sqrt(1.0 - (1.0 - distance) ** 2), 0.0])


_VOICES = {"ann": np.array([1.0, 0.0, 0.0]), "bo": np.array([0.0, 0.0, 1.0]), "cy": _voice(0.5)}


class _Annotation:
    def __init__(self, turns):
        self.turns = turns

    def labels(self):
        return sorted({label for label, _, _ in self.turns})

    def itertracks(self, yield_label):
        return [(SimpleNamespace(start=s, end=e), None, label) for label, s, e in self.turns]


class _Meeting:
    """The pipeline: it hears the part of *script* ``(person, start, end)`` that falls in the audio it gets."""

    def __init__(self, script, voices=None, on_call=None, drift=None, exclusive=None):
        self.script, self.voices, self.on_call = script, voices or _VOICES, on_call
        self.drift = drift or {}  # (person, window start): the print that window gives instead
        self.exclusive = exclusive  # a script with one speaker at a time, when it differs
        self.calls: list = []  # (window start, frames, keyword arguments)

    def __call__(self, audio, hook, **kwargs):
        samples = audio["waveform"]
        start, frames = round(float(samples[0, 0]) * 32768), samples.shape[1]
        self.calls.append((start, frames, kwargs))
        if self.on_call:
            self.on_call(len(self.calls))
        seconds = frames // audio["sample_rate"]
        hook("segmentation", SimpleNamespace(data=np.ones((seconds, 10, 1), dtype=np.float32)))
        heard = _heard(self.script, start, seconds)
        people = sorted({p for p, _, _ in heard}, reverse=len(self.calls) % 2 == 0)  # names differ between windows
        local = {person: f"SPEAKER_{n:02d}" for n, person in enumerate(people)}
        annotation = _Annotation([(local[p], s, e) for p, s, e in heard])
        alone = annotation
        if self.exclusive:
            alone = _Annotation([(local[p], s, e) for p, s, e in _heard(self.exclusive, start, seconds)])
        prints = [self.drift.get((p, start), self.voices[p]) for p in people]
        return SimpleNamespace(
            speaker_diarization=annotation,
            exclusive_speaker_diarization=alone,
            speaker_embeddings=np.array(prints),
        )


def _heard(script, start, seconds):
    inside = [(p, max(s, start) - start, min(e, start + seconds) - start) for p, s, e in script]
    return [(p, s, e) for p, s, e in inside if e > s]


@pytest.fixture(autouse=True)
def _short_windows(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_SEPARATION_WINDOW_SECONDS", str(_WINDOW))
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_SEPARATION_OVERLAP_SECONDS", str(_OVERLAP))
    monkeypatch.setattr(separation_memory, "available_memory_bytes", lambda: _TIGHT)
    monkeypatch.setattr(diarization_service, "_pyannote_available", True)
    monkeypatch.setattr(diarization_service, "free_gpu_memory", lambda: None)
    monkeypatch.setattr(diarization_service, "lazy_torch", lambda: SimpleNamespace(from_numpy=lambda array: array))


def _recording(tmp_path, seconds: int) -> str:
    path = tmp_path / "audio.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(_RATE)
        out.writeframes(np.repeat(np.arange(seconds, dtype="<i2"), _RATE).tobytes())
    return str(path)


def _plenty(monkeypatch):
    monkeypatch.setattr(separation_memory, "available_memory_bytes", lambda: _AMPLE)


def _fail_on(number: int, error: Exception):
    def fail(call):
        if call == number:
            raise error

    return fail


def _service(pipeline):
    service = diarization_service.DiarizationService()
    service._pipeline = pipeline
    return service


async def _separate(tmp_path, meeting, seconds=2400, **limits):
    turns = await _service(meeting).diarize(_recording(tmp_path, seconds), **limits)
    return turns, [turn.to_tuple() for turn in turns]


def _labels_at(turns, *times):
    return [next(label for label, s, e in turns if s <= t < e) for t in times]


@pytest.mark.asyncio
async def test_one_person_keeps_one_label_after_a_long_silence(tmp_path):
    meeting = _Meeting([("ann", 10, 100), ("bo", 200, 1900), ("ann", 2000, 2100)])

    _, turns = await _separate(tmp_path, meeting)

    assert len(meeting.calls) == 6
    early, between, late = _labels_at(turns, 50, 1000, 2050)
    assert early == late != between
    assert len({label for label, _, _ in turns}) == 2


@pytest.mark.asyncio
async def test_similar_voices_that_never_share_a_window_stay_two_people(tmp_path):
    meeting = _Meeting([("ann", 10, 200), ("cy", 1600, 1800)])

    _, turns = await _separate(tmp_path, meeting)

    assert len(meeting.calls) == 6
    assert len(set(_labels_at(turns, 50, 1700))) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("distance, setting, people", [(0.30, None, 1), (0.40, None, 2), (0.40, "0.45", 1)])
async def test_the_link_distance_decides_on_both_sides(monkeypatch, tmp_path, distance, setting, people):
    if setting:
        monkeypatch.setenv("AUTOBOT_TRANSCRIBER_SEPARATION_LINK_DISTANCE", setting)
    voices = {"one": _VOICES["ann"], "other": _voice(distance)}
    meeting = _Meeting([("one", 10, 200), ("other", 1600, 1800)], voices)

    _, turns = await _separate(tmp_path, meeting)

    assert len(meeting.calls) == 6
    assert len(set(_labels_at(turns, 50, 1700))) == people


@pytest.mark.asyncio
async def test_two_speakers_of_one_window_are_not_joined_however_alike(tmp_path):
    voices = {"one": _VOICES["ann"], "other": _voice(0.01)}
    meeting = _Meeting([("one", 10, 100), ("other", 100, 200), ("one", 1000, 1100)], voices)

    _, turns = await _separate(tmp_path, meeting)

    assert len(meeting.calls) == 6
    assert len(set(_labels_at(turns, 50, 150))) == 2


@pytest.mark.asyncio
async def test_no_turn_is_lost_doubled_or_cut_at_a_border_and_overlap_stays(tmp_path):
    script = [("ann", 0, 500), ("bo", 500, 560), ("ann", 530, 700), ("bo", 1000, 1600), ("ann", 1600, 2400)]
    meeting = _Meeting(script)

    segments, turns = await _separate(tmp_path, meeting)

    assert len(meeting.calls) == 6  # turns cross the cuts at 540, 1020, 1500 and 1920
    ann, bo = "SPEAKER_00", "SPEAKER_01"
    expected = [(ann, 0, 500), (bo, 500, 560), (ann, 530, 700), (bo, 1000, 1600), (ann, 1600, 2400)]
    assert turns == expected
    assert [turn.to_tuple() for turn in segments.exclusive] == expected
    assert overlap_regions(segments) == [(530, 560)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script, limits, people",
    [
        ([("ann", 10, 100), ("bo", 700, 800), ("cy", 1600, 1700)], {"min_speakers": 2, "max_speakers": 2}, 2),
        ([("ann", 10, 100), ("close", 1600, 1700), ("bo", 2000, 2100)], {"min_speakers": 3, "max_speakers": 3}, 3),
        ([("ann", 10, 100), ("bo", 700, 800), ("cy", 1600, 1700)], {"max_speakers": 2}, 2),
        ([("ann", 10, 100), ("close", 1600, 1700)], {"min_speakers": 2}, 2),
    ],
    ids=["exact below what was heard", "exact above what the distance gives", "maximum", "minimum"],
)
async def test_the_number_of_speakers_holds_for_the_whole_recording(tmp_path, script, limits, people):
    meeting = _Meeting(script, {**_VOICES, "close": _voice(0.1)})

    _, turns = await _separate(tmp_path, meeting, **limits)

    assert len(meeting.calls) == 6
    assert len({label for label, _, _ in turns}) == people
    assert sum(e - s for _, s, e in turns) == sum(e - s for _, s, e in script)  # joining people loses no speech
    per_window = {"max_speakers": limits["max_speakers"]} if "max_speakers" in limits else {}
    assert all(kwargs == per_window for _, _, kwargs in meeting.calls[1:])  # a window may hold fewer than the minimum


@pytest.mark.asyncio
async def test_a_speaker_without_an_embedding_keeps_their_turns(tmp_path):
    voices = {**_VOICES, "bo": np.zeros(3)}  # the library pads with zeros where it has no embedding
    meeting = _Meeting([("ann", 10, 100), ("bo", 200, 300), ("ann", 2000, 2100)], voices)

    segments, turns = await _separate(tmp_path, meeting)

    assert len(set(_labels_at(turns, 50, 250))) == 2
    assert segments.method["unplaced_speakers"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error, reason", [(ValueError("bad"), REASON_ERROR), (MemoryError(), REASON_MEMORY)])
async def test_one_failed_window_fails_the_whole_separation(tmp_path, error, reason):
    fail = _fail_on(4, error)  # the whole run is the first call, so this is the third window
    meeting = _Meeting([("ann", 0, 2400)], on_call=fail)

    with pytest.raises(SeparationError, match="Window 3 of 5") as caught:
        await _separate(tmp_path, meeting)

    assert caught.value.reason == reason
    assert len(meeting.calls) == 4
    result = await run_separation(_service(_Meeting([("ann", 0, 2400)], on_call=fail)), _recording(tmp_path, 2400))
    assert (result.turns, result.reason) == ([], reason)  # never the windows that did work


@pytest.mark.asyncio
async def test_a_window_without_embeddings_is_a_failure(tmp_path):
    def pipeline(audio, hook, **_kwargs):
        if audio["waveform"].shape[1] > _WINDOW * _RATE:
            raise MemoryError
        return SimpleNamespace(speaker_diarization=_Annotation([("SPEAKER_00", 0.0, 5.0)]))

    with pytest.raises(SeparationError, match="Window 1 of 5: .*no voice embedding"):
        await _service(pipeline).diarize(_recording(tmp_path, 2400))


@pytest.mark.asyncio
async def test_a_window_whose_audio_is_short_is_a_failure(monkeypatch, tmp_path):
    filled = diarization_service._float_samples
    monkeypatch.setattr(diarization_service, "_float_samples", lambda *args: filled(*args)[:, :100])

    with pytest.raises(SeparationError, match="Window 1 of 5: The audio ends before"):
        await _separate(tmp_path, _Meeting([("ann", 0, 2400)], on_call=_fail_on(1, MemoryError())))


@pytest.mark.asyncio
async def test_progress_is_reported_after_each_window(monkeypatch, tmp_path):
    logger = MagicMock()
    monkeypatch.setattr(diarization_service, "logger", logger)

    await _separate(tmp_path, _Meeting([("ann", 0, 2400)]))

    done = [c.args[1:] for c in logger.info.call_args_list if c.args[0] == "Separated window %d of %d"]
    assert done == [(n, 5) for n in range(1, 6)]


@pytest.mark.asyncio
@pytest.mark.parametrize("stuck, started", [(1, 1), (3, 3)], ids=["in the whole run", "between windows"])
async def test_a_cancelled_run_starts_no_further_window(tmp_path, stuck, started):
    entered, release, left = threading.Event(), threading.Event(), threading.Event()

    def block(call):
        if call == stuck:
            entered.set()
            release.wait(10)
            left.set()

    meeting = _Meeting([("ann", 0, 2400)], on_call=block)
    work = asyncio.create_task(_service(meeting).diarize(_recording(tmp_path, 2400)))
    assert await asyncio.to_thread(entered.wait, 10)

    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    release.set()
    assert await asyncio.to_thread(left.wait, 10)
    await asyncio.get_running_loop().shutdown_default_executor()  # every thread of the run has ended

    assert len(meeting.calls) == started


@pytest.mark.asyncio
async def test_what_is_compared_at_once_does_not_grow_with_the_recording(monkeypatch, tmp_path):
    compared: list = []

    def count(samples):
        compared.append(samples)
        if samples > _WINDOW:
            raise SeparationError(REASON_MEMORY, "too many stretches")

    monkeypatch.setattr(separation_memory, "require_clustering_memory", count)
    for seconds in (1200, 2400, 4800):
        meeting = _Meeting([("ann", 0, seconds)])
        compared.clear()

        await _separate(tmp_path, meeting, seconds=seconds)

        assert max(frames for _, frames, _ in meeting.calls[1:]) == _WINDOW * _RATE
        assert compared[0] == seconds  # the refused whole run
        assert max(compared[1:]) == _WINDOW  # one stretch a second in this fake, as many as one window holds
        assert len(compared) == len(meeting.calls)  # the early stop looks at every run


@pytest.mark.asyncio
async def test_the_early_stop_for_memory_ends_the_whole_separation(monkeypatch, tmp_path):
    monkeypatch.setattr(separation_memory, "available_memory_bytes", lambda: 2**10)

    with pytest.raises(SeparationError, match="Window 1 of 5: Separating the speakers needs") as caught:
        await _separate(tmp_path, _Meeting([("ann", 0, 2400)]))

    assert caught.value.reason == REASON_MEMORY


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [_WINDOW, 2400, 4800])
async def test_a_recording_that_fits_takes_one_run_as_before_however_long(monkeypatch, tmp_path, seconds):
    _plenty(monkeypatch)
    meeting = _Meeting([("bo", 10, 100), ("ann", 200, 600)])

    segments, turns = await _separate(tmp_path, meeting, seconds=seconds, min_speakers=2, max_speakers=2)

    assert meeting.calls == [(0, seconds * _RATE, {"min_speakers": 2, "max_speakers": 2})]
    assert turns == [("SPEAKER_01", 10, 100), ("SPEAKER_00", 200, 600)]  # the pipeline's own labels
    assert segments.method == {"windows": 1}


@pytest.mark.asyncio
async def test_a_recording_that_does_not_fit_is_separated_in_windows(tmp_path):
    meeting = _Meeting([("ann", 0, 900)])

    segments, turns = await _separate(tmp_path, meeting, seconds=900)

    assert [(start, frames) for start, frames, _ in meeting.calls] == [(0, 9000), (0, 6000), (300, 6000)]
    assert turns == [("SPEAKER_00", 0, 900)]
    assert (segments.method["windows"], segments.method["speakers"]) == (2, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        MemoryError(),
        RuntimeError("CUDA out of memory"),
        RuntimeError("DefaultCPUAllocator: can't allocate memory"),
        RuntimeError("std::bad_alloc"),
        OSError(errno.ENOMEM, "Cannot allocate memory"),
    ],
    ids=["python", "card", "torch on the host", "C++", "the system"],
)
async def test_a_whole_run_out_of_memory_goes_over_to_windows(monkeypatch, tmp_path, error):
    _plenty(monkeypatch)
    meeting = _Meeting([("ann", 0, 2400)], on_call=_fail_on(1, error))

    segments, turns = await _separate(tmp_path, meeting)

    assert len(meeting.calls) == 6
    assert turns == [("SPEAKER_00", 0, 2400)]
    assert segments.method["windows"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ValueError("bad"), OSError(errno.EIO, "I/O error"), RuntimeError("bad shape")])
async def test_a_whole_run_that_fails_otherwise_is_not_run_again_in_windows(tmp_path, error):
    meeting = _Meeting([("ann", 0, 2400)], on_call=_fail_on(1, error))

    with pytest.raises(SeparationError) as caught:
        await _separate(tmp_path, meeting)

    assert caught.value.reason == REASON_ERROR
    assert len(meeting.calls) == 1


@pytest.mark.asyncio
async def test_a_recording_no_longer_than_a_window_keeps_the_refusal(monkeypatch, tmp_path):
    monkeypatch.setattr(separation_memory, "available_memory_bytes", lambda: 2**10)
    meeting = _Meeting([("ann", 0, _WINDOW)])

    with pytest.raises(SeparationError, match="^Separating the speakers needs") as caught:
        await _separate(tmp_path, meeting, seconds=_WINDOW)

    assert caught.value.reason == REASON_MEMORY
    assert len(meeting.calls) == 1


@pytest.mark.asyncio
async def test_a_speaker_heard_in_one_window_only_keeps_their_own_label(tmp_path):
    meeting = _Meeting([("ann", 0, 2400), ("bo", 1100, 1200)])  # only the third window reaches 1100 to 1200

    segments, turns = await _separate(tmp_path, meeting)

    assert turns == [("SPEAKER_00", 0, 2400), ("SPEAKER_01", 1100, 1200)]
    assert (segments.method["speakers"], segments.method["unplaced_speakers"]) == (2, 0)


def _speaker(window: int, label: str, voice: np.ndarray, seconds: float = 60.0) -> Heard:
    return Heard(window, label, seconds, voice)


def test_a_voice_split_in_one_window_is_joined_before_two_people_are():
    heard = [_speaker(0, "a", _voice(0.0)), _speaker(0, "a2", _voice(0.05)), _speaker(1, "b", _VOICES["bo"])]

    first, second, other = link_speakers(heard, distance=0.35, minimum=2, maximum=2)

    assert first == second != other


def test_over_the_limit_two_people_of_one_window_stay_while_others_are_near_enough():
    heard = [_speaker(0, "a", _voice(0.0)), _speaker(0, "b", _voice(0.05)), _speaker(1, "c", _voice(0.3))]

    first, second, _ = link_speakers(heard, distance=0.35, minimum=2, maximum=2)

    assert first != second


def test_a_speaker_without_a_voice_does_not_split_another_to_reach_the_minimum():
    heard = [_speaker(0, "a", _voice(0.0)), _speaker(1, "a", _voice(0.05)), Heard(1, "u", 60.0, None)]

    first, again, unplaced = link_speakers(heard, distance=0.35, minimum=2)

    assert first == again != unplaced


@pytest.mark.parametrize(
    "before, after, pairs",
    [
        ([("a", 0, 100), ("b", 100, 200)], [("x", 100, 200), ("y", 0, 100)], [("a", "y"), ("b", "x")]),
        ([("a", 0, 100)], [("x", 0, 50)], []),
        ([("a", 99, 100)], [("x", 99, 100)], []),
        ([("a", 0, 100)], [("x", 0, 100), ("y", 0, 100)], []),
    ],
    ids=["swapped labels", "half of the time", "a sliver", "two candidates"],
)
def test_only_a_clear_match_in_the_overlap_counts(before, after, pairs):
    assert sorted(match_overlap(before, after, 0, 200)) == pairs


@pytest.mark.asyncio
async def test_someone_talking_across_a_cut_stays_one_person_whatever_the_two_prints_say(tmp_path):
    meeting = _Meeting([("ann", 350, 550)], drift={("ann", 300): _voice(0.6)})

    _, turns = await _separate(tmp_path, meeting, seconds=900)

    assert turns == [("SPEAKER_00", 350, 550)]


@pytest.mark.asyncio
async def test_two_people_who_swap_in_the_overlap_are_not_joined(tmp_path):
    voices = {"ann": _VOICES["ann"], "bo": _voice(0.01)}
    meeting = _Meeting([("ann", 0, 420), ("bo", 420, 900)], voices)

    _, turns = await _separate(tmp_path, meeting, seconds=900)

    assert turns == [("SPEAKER_00", 0, 420), ("SPEAKER_01", 420, 900)]


@pytest.mark.parametrize(
    "first, second, count",
    [
        ([("a", 400.0, 449.98)], [("a", 450.01, 500.0)], 1),
        ([("a", 400.0, 449.8)], [("a", 450.2, 500.0)], 2),
        ([("a", 400.0, 420.0), ("a", 420.03, 440.0)], [], 2),
    ],
    ids=["frames that do not line up at the cut", "a pause at the cut", "the same gap away from a cut"],
)
def test_only_a_frame_sized_gap_at_a_cut_is_closed(first, second, count):
    windows = plan_windows(9000, 10, _WINDOW, _OVERLAP)  # the cut is at 450
    heard = [[_speaker(index, "a", _VOICES["ann"])] if turns else [] for index, turns in enumerate((first, second))]
    outputs = [WindowOutput(turns, None, voices) for turns, voices in zip((first, second), heard)]

    assert len(combine(windows, outputs, distance=0.35).turns) == count


@pytest.mark.asyncio
async def test_the_turns_without_overlaps_are_kept_apart_from_those_with(tmp_path):
    alone = [("ann", 0, 400), ("bo", 400, 420), ("ann", 420, 900)]
    meeting = _Meeting([("ann", 0, 900), ("bo", 400, 420)], exclusive=alone)

    segments, turns = await _separate(tmp_path, meeting, seconds=900)

    ann, bo = "SPEAKER_00", "SPEAKER_01"
    assert turns == [(ann, 0, 900), (bo, 400, 420)]
    assert [t.to_tuple() for t in segments.exclusive] == [(ann, 0, 400), (bo, 400, 420), (ann, 420, 900)]


@pytest.mark.asyncio
async def test_a_limit_below_the_people_met_in_pairs_joins_two_of_them(monkeypatch, tmp_path):
    logger = MagicMock()
    monkeypatch.setattr(speaker_windows, "logger", logger)
    script = [("ann", 10, 100), ("bo", 110, 200), ("bo", 1100, 1200), ("cy", 1210, 1300)]
    script += [("cy", 2000, 2100), ("ann", 2110, 2200)]  # every two of the three share a window

    _, turns = await _separate(tmp_path, _Meeting(script), max_speakers=2)

    assert len({label for label, _, _ in turns}) == 2
    assert sum(e - s for _, s, e in turns) == sum(e - s for _, s, e in script)
    assert any("joins two speakers" in c.args[0] for c in logger.warning.call_args_list)


@pytest.mark.asyncio
async def test_fewer_speakers_than_asked_for_are_still_matched_by_voice_and_reported(tmp_path):
    meeting = _Meeting([("ann", 10, 100), ("bo", 700, 800), ("ann", 2000, 2100)])

    segments, turns = await _separate(tmp_path, meeting, min_speakers=5, max_speakers=5)

    assert len({label for label, _, _ in turns}) == 2
    assert (segments.method["speakers"], segments.method["requested_speakers"]) == (2, 5)


@pytest.mark.asyncio
async def test_a_number_of_speakers_that_is_met_is_not_reported(tmp_path):
    meeting = _Meeting([("ann", 10, 100), ("bo", 700, 800)])

    segments, _ = await _separate(tmp_path, meeting, min_speakers=2, max_speakers=2)

    assert "requested_speakers" not in segments.method


@pytest.mark.asyncio
async def test_the_failed_run_is_let_go_before_the_windows_start(monkeypatch, tmp_path):
    seen: list = []
    windows = diarization_service.DiarizationService._separate_windows

    async def watched(self, *args):
        seen.append(sys.exc_info()[0])  # an exception still being handled holds the failed run's arrays
        return await windows(self, *args)

    monkeypatch.setattr(diarization_service, "free_gpu_memory", lambda: seen.append("freed"))
    monkeypatch.setattr(diarization_service.DiarizationService, "_separate_windows", watched)

    await _separate(tmp_path, _Meeting([("ann", 0, 2400)]))

    assert seen == ["freed", None]
