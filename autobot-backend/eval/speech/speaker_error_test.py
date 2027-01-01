# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaker-separation error rate against hand-calculated examples (#23654)."""

import pytest

from eval.speech.speaker_error import SpeakerErrors, Turn, score_speakers


def _turns(*rows):
    return [Turn(*row) for row in rows]


def test_the_same_turns_under_other_labels_are_no_error():
    reference = _turns(("A", 0, 10), ("B", 10, 20))
    found = _turns(("x", 0, 10), ("y", 10, 20))
    assert score_speakers(reference, found) == SpeakerErrors(0, 0, 0, 20)


def test_a_second_voice_in_an_overlap_that_is_not_found_is_missed():
    reference = _turns(("A", 0, 10), ("B", 5, 10))
    scored = score_speakers(reference, _turns(("x", 0, 10)))
    assert scored == SpeakerErrors(missed=5, reference_seconds=15)
    assert scored.rate == pytest.approx(1 / 3)


def test_fewer_speakers_found_than_spoke_is_confusion():
    reference = _turns(("A", 0, 10), ("B", 10, 20))
    assert score_speakers(reference, _turns(("x", 0, 20))) == SpeakerErrors(confusion=10, reference_seconds=20)


def test_more_speakers_found_than_spoke_is_confusion():
    found = _turns(("x", 0, 15), ("y", 15, 20))
    assert score_speakers(_turns(("A", 0, 20)), found) == SpeakerErrors(confusion=5, reference_seconds=20)


def test_speech_found_where_there_is_none_is_a_false_alarm():
    scored = score_speakers(_turns(("A", 0, 10)), _turns(("x", 0, 12)))
    assert scored == SpeakerErrors(false_alarm=2, reference_seconds=10)


def test_the_mapping_is_the_best_overall_not_the_largest_pair_first():
    # x shares 5 s with A and 4 s with B; y shares 4 s with A. x->B, y->A gets 8 s right; x->A only 5 s.
    reference = _turns(("A", 0, 9), ("B", 9, 13))
    found = _turns(("x", 0, 5), ("x", 9, 13), ("y", 5, 9))
    assert score_speakers(reference, found) == SpeakerErrors(confusion=5, reference_seconds=13)


def test_nothing_found_is_all_missed():
    assert score_speakers(_turns(("A", 0, 10)), []).rate == pytest.approx(1.0)


def test_no_reference_speech_is_no_rate():
    with pytest.raises(ValueError):
        score_speakers([], _turns(("x", 0, 1))).rate
