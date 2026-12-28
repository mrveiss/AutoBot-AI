# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Audio is cut per turn from the turns that never overlap, so no word is transcribed twice (#23662)."""

from types import SimpleNamespace

import pytest

from media.audio.diarization_service import SpeakerSegment, SpeakerTurns
from transcriber.draft import run_separation
from transcriber.per_turn import readable_turns
from transcriber.turns import overlap_regions


@pytest.mark.asyncio
async def test_overlapped_time_is_sliced_once_and_still_flagged():
    heard = SpeakerTurns([SpeakerSegment("A", 0.0, 6.0), SpeakerSegment("B", 4.0, 10.0)])
    heard.exclusive = [SpeakerSegment("A", 0.0, 5.0), SpeakerSegment("B", 5.0, 10.0)]

    async def diarize(*_args, **_kwargs):
        return heard

    separation = await run_separation(SimpleNamespace(diarize=diarize), "a.wav")
    cut = [(t.start_time, t.end_time) for t in readable_turns(separation)]
    assert cut == [(0.0, 5.0), (5.0, 10.0)]
    assert overlap_regions(separation.turns) == [(4.0, 6.0)]


def test_three_voices_at_once_count_the_time_once():
    turns = [SpeakerSegment("A", 0, 1), SpeakerSegment("B", 0.9, 1), SpeakerSegment("C", 0.9, 1)]
    assert overlap_regions(turns) == [(0.9, 1)]
