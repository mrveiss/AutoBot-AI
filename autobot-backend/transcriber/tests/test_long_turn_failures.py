# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failed piece of a long turn takes no understood piece with it (#23731). Generated tones; no model runs."""

import math
import struct
import wave
from unittest.mock import AsyncMock

import pytest

from media.audio import pipeline
from media.audio.diarization_service import SpeakerSegment
from transcriber import per_turn
from transcriber.draft import SeparationResult
from transcriber.per_turn import RecordingRoute, draft_per_turn
from voice_processing.providers import (
    ENGINE_FAILED,
    PROVIDER_FAILED,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
)

_RATE = 16_000


@pytest.fixture
def recording(tmp_path, monkeypatch) -> str:
    """13.5 s with pauses that cut one turn into 0-4.5, 4.5-9 and 9-13.5."""
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS", "5")
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS", "5")
    path = tmp_path / "turn.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(_RATE)
        for seconds, amplitude in ((4.5, 9000), (0.5, 0), (4.0, 9000), (0.5, 0), (4.0, 9000)):
            count = int(_RATE * seconds)
            out.writeframes(b"".join(struct.pack("<h", int(amplitude * math.sin(i / 6))) for i in range(count)))
    return str(path)


def _said(text: str) -> list:
    return [TranscriptSegment(text, 0.0, 0.0, 0.9)]


class _Engine:
    """Answers each call with the next of *answers*; an exception among them is raised."""

    provider_name, diarizes = "fake", False

    def __init__(self, *answers, external=False):
        self.transcribe = AsyncMock(side_effect=list(answers))
        self.is_external = external

    def is_available(self):
        return True


def _registry(engine: _Engine) -> SpeechProviderRegistry:
    registry = SpeechProviderRegistry()
    registry.register("en", engine)
    if engine.is_external:
        registry.declare_opt_in(engine, lambda: True)
        registry.declare_choice(lambda: engine.provider_name)
    return registry


async def _draft(engine: _Engine, wav: str, *turns):
    separation = SeparationResult("ran", turns=[SpeakerSegment(*t) for t in turns or [("A", 0.0, 13.5)]])
    return await draft_per_turn(_registry(engine), wav, separation, RecordingRoute("en", "en"))


@pytest.mark.asyncio
async def test_a_failed_middle_piece_keeps_the_others_and_names_the_missing_stretch(recording):
    engine = _Engine(_said("first"), RuntimeError("down"), _said("third"))
    draft = await _draft(engine, recording)
    assert [(s.text, s.start_time) for s in draft.segments] == [("first", 0.0), ("third", 9.0)]
    assert draft.unrecognised == [[4.5, 9.0, ENGINE_FAILED]]
    assert draft.failed_turns == 0  # the turn was heard
    assert draft.noise_turns == 0


@pytest.mark.asyncio
async def test_a_turn_of_which_every_piece_fails_is_one_failed_turn(recording):
    engine = _Engine(*[RuntimeError("down")] * 3)
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await _draft(engine, recording)
    assert engine.transcribe.await_count == 3  # each piece was tried
    assert caught.value.unrecognised == [[0.0, 13.5, ENGINE_FAILED]]  # touching pieces are one stretch
    assert caught.value.reasons == ["fake: RuntimeError"]


@pytest.mark.asyncio
async def test_a_failed_turn_beside_a_heard_one_is_counted_once(recording):
    engine = _Engine(*[RuntimeError("down")] * 2, _said("other"))
    draft = await _draft(engine, recording, ("A", 0.0, 9.0), ("B", 9.0, 13.5))
    assert (draft.failed_turns, [s.text for s in draft.segments]) == (1, ["other"])
    assert draft.unrecognised == [[0.0, 9.0, ENGINE_FAILED]]


@pytest.mark.asyncio
async def test_a_hung_engine_ends_the_run_at_the_piece_where_it_hangs(recording, monkeypatch):
    monkeypatch.setattr(per_turn, "whisper_engine_hung", lambda: False)
    engine = _Engine(_said("first"), pipeline.TranscriptionEngineHung(), _said("third"))
    with pytest.raises(TranscriptionUnavailableError):
        await _draft(engine, recording)
    assert engine.transcribe.await_count == 2


@pytest.mark.asyncio
async def test_a_provider_that_fails_a_piece_is_sent_no_later_one(recording):
    engine = _Engine(_said("first"), RuntimeError("down"), _said("never"), external=True)
    draft = await _draft(engine, recording)
    assert [s.text for s in draft.segments] == ["first"]
    assert engine.transcribe.await_count == 2
    assert draft.unrecognised == [[4.5, 13.5, PROVIDER_FAILED]]
