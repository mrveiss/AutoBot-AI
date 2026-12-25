# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Word times become segments without changing the text (#23662)."""

from voice_processing.providers.word_segments import group_text, group_words, words_of


def _chunk(text, start, end):
    return {"text": text, "timestamp": (start, end)}


def test_the_text_keeps_the_spacing_of_the_engine():
    latin = words_of([_chunk(" Labdien", 0.0, 0.5), _chunk(" visiem", 0.5, 1.0)])
    unspaced = words_of([_chunk("今日", 0.0, 0.5), _chunk("は", 0.5, 0.7)])
    assert (group_text(latin), group_text(unspaced)) == ("Labdien visiem", "今日は")
    assert [w["word"] for w in latin] == ["Labdien", "visiem"]


def test_a_word_without_a_time_keeps_its_text_and_borrows_the_previous_end():
    words = words_of([_chunk(" one", 0.0, 0.5), {"text": " two", "timestamp": (None, None)}, {"text": " three"}])
    assert group_text(words) == "one two three"
    assert [(w["start"], w["end"]) for w in words] == [(0.0, 0.5), (0.5, 0.5), (0.5, 0.5)]


def test_nothing_timed_means_no_words():
    assert words_of([{"text": " one"}, {"text": " two", "timestamp": (None, None)}]) == []


def test_a_sentence_end_and_a_pause_start_a_new_segment():
    words = words_of([_chunk(" Yes.", 0.0, 0.4), _chunk(" And", 0.5, 0.8), _chunk(" then", 9.0, 9.4)])
    assert [group_text(group) for group in group_words(words)] == ["Yes.", "And", "then"]


def test_a_segment_never_passes_the_longest_length(monkeypatch):
    monkeypatch.setenv("AUTOBOT_WORD_SEGMENT_MAX_SECONDS", "2.0")
    words = words_of([_chunk(" one", 0.0, 1.0), _chunk(" two", 1.0, 2.0), _chunk(" three", 2.0, 2.5)])
    assert [group_text(group) for group in group_words(words)] == ["one two", "three"]
