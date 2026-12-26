# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaker names suggested from how the next speaker is introduced (#23672). Invented names and text."""

from transcriber.name_suggestions import rules_for, suggest

PEOPLE = [
    {"id": 1, "name": "Zanda Kalniņa", "is_placeholder": 0},
    {"id": 2, "name": "Oskars Liepa", "is_placeholder": 0},
]
SPEAKERS = [{"id": i, "label": f"SPEAKER_0{i}", "display_name": f"SPEAKER_0{i}"} for i in range(3)]


def _talk(*turns):
    return [{"id": i, "speaker_id": s, "start_time": float(i), "text": t} for i, (s, t) in enumerate(turns)]


def test_an_inflected_name_before_a_change_of_speaker_suggests_the_next_speaker():
    segments = _talk((0, "Vārds tiek dots Zandai Kalniņai"), (1, "Paldies, sākšu ar budžetu"))
    (found,) = suggest(segments, PEOPLE, SPEAKERS, "lv")
    assert (found["speaker_id"], found["name"]) == (1, "Zanda Kalniņa")
    assert found["turns"][0]["segment_id"] == 0 and found["turns"][0]["next_segment_id"] == 1


def test_a_name_only_mentioned_suggests_nothing():
    segments = _talk((0, "Vakar runāju ar Zandu Kalniņu"), (0, "un turpinām darba kārtību"))
    assert suggest(segments, PEOPLE, SPEAKERS, "lv") == []


def test_conflicting_names_for_one_speaker_remove_the_suggestion():
    segments = _talk(
        (0, "Lūdzu, Zandai Kalniņai"),
        (1, "Paldies"),
        (0, "Tagad Oskaram Liepam"),
        (1, "Labi"),
    )
    assert suggest(segments, PEOPLE, SPEAKERS, "lv") == []


def test_one_person_offered_to_two_speakers_is_said_so(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_NAME_MIN_CONFIDENCE", "0.3")
    segments = _talk((0, "Zandai Kalniņai"), (1, "Paldies"), (0, "Zandai Kalniņai"), (2, "Paldies"))
    found = suggest(segments, PEOPLE, SPEAKERS, "lv")
    assert {f["speaker_id"]: f["shared_with"] for f in found} == {1: [2], 2: [1]}


def test_a_speaker_the_user_named_is_left_alone():
    named = [SPEAKERS[0], {"id": 1, "label": "SPEAKER_01", "display_name": "Someone Else"}]
    assert suggest(_talk((0, "Zandai Kalniņai"), (1, "Paldies")), PEOPLE, named, "lv") == []


def test_matching_rules_are_data_per_language():
    assert rules_for("lv")["endings"] and rules_for("ru")["endings"]
    assert rules_for("xx") == rules_for(None)


def test_a_person_already_linked_to_another_speaker_is_not_offered_again():
    linked = [{**SPEAKERS[0], "display_name": "Zanda Kalniņa", "project_speaker_id": 1}, *SPEAKERS[1:]]
    segments = _talk((0, "Lūdzu, Oskaram Liepam"), (2, "Paldies"), (0, "Zandai Kalniņai"), (1, "Labi"))

    found = suggest(segments, PEOPLE, linked, "lv")

    assert [(f["speaker_id"], f["name"]) for f in found] == [(2, "Oskars Liepa")]


def test_the_turn_shown_is_the_one_that_says_the_name():
    segments = _talk((0, "Vārds Zandai Kalniņai"), (0, "lūdzu"), (1, "Paldies"))

    (found,) = suggest(segments, PEOPLE, SPEAKERS, "lv")

    (turn,) = found["turns"]
    assert (turn["segment_id"], turn["text"], turn["next_segment_id"]) == (0, "Vārds Zandai Kalniņai", 2)
