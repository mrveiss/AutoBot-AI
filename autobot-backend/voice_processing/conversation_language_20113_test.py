# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which language a voice turn is in (#20113). Identification is stood in for: this shows the rule, not the hearing."""

from unittest.mock import AsyncMock

import pytest

from media.audio import pipeline, recorded_model
from voice_processing import conversation_language as turns


@pytest.fixture(autouse=True)
def settled(monkeypatch):
    monkeypatch.setattr(turns, "configured_speech_language", lambda: None)
    monkeypatch.setattr(turns, "_model_takes", lambda code: True)


def _hears(monkeypatch, heard):
    monkeypatch.setattr(turns, "_identify", AsyncMock(return_value=heard))


@pytest.mark.asyncio
@pytest.mark.parametrize("spoken", ["lv", "en"])
async def test_a_sure_guess_over_a_long_enough_clip_is_the_turns_language(monkeypatch, spoken):
    _hears(monkeypatch, (spoken, 0.9, 2.0))

    turn = await turns.turn_language(b"audio", "", "de", "fr")

    assert (turn.code, turn.source, turn.recognise_as) == (spoken, turns.SPOKEN, spoken)


@pytest.mark.asyncio
@pytest.mark.parametrize("heard", [("en", 0.3, 5.0), ("en", 0.99, 0.5)], ids=["unsure", "short"])
async def test_an_uncertain_turn_keeps_the_last_ones_language(monkeypatch, heard):
    _hears(monkeypatch, heard)

    turn = await turns.turn_language(b"audio", "", "lv", "fr")

    assert (turn.code, turn.source, turn.heard, turn.recognise_as) == ("lv", turns.CARRIED, "en", "lv")


@pytest.mark.asyncio
@pytest.mark.parametrize("configured, expected", [(None, "fr"), ("de", "de")])
async def test_a_first_uncertain_turn_takes_the_speech_setting_else_the_page(monkeypatch, configured, expected):
    _hears(monkeypatch, ("en", 0.2, 5.0))
    monkeypatch.setattr(turns, "configured_speech_language", lambda: configured)

    turn = await turns.turn_language(b"audio", "", "", "fr-FR")

    assert (turn.code, turn.source, turn.recognise_as) == (expected, turns.PREFERENCE, expected)


@pytest.mark.asyncio
async def test_with_nothing_known_the_turn_has_no_language(monkeypatch):
    _hears(monkeypatch, ("", 0.0, 0.0))

    turn = await turns.turn_language(b"audio", "", "", "")

    assert (turn.fields(), turn.recognise_as) == ({}, "")


@pytest.mark.asyncio
async def test_where_nothing_can_be_identified_recognition_runs_as_without_it(monkeypatch):
    """An English-only model answers no guess: naming a carried language to it would fail the turn."""
    _hears(monkeypatch, ("", 0.0, 0.0))

    turn = await turns.turn_language(b"audio", "", "lv", "en")

    assert (turn.code, turn.source, turn.recognise_as) == ("lv", turns.CARRIED, "")


@pytest.mark.asyncio
async def test_a_failing_identification_does_not_fail_the_turn(monkeypatch):
    monkeypatch.setattr(turns, "_identify", AsyncMock(side_effect=RuntimeError("no engine")))

    turn = await turns.turn_language(b"audio", "", "lv", "en")

    assert (turn.code, turn.source) == ("lv", turns.CARRIED)


@pytest.mark.asyncio
async def test_a_language_the_model_does_not_list_is_not_given_to_it(monkeypatch):
    _hears(monkeypatch, ("en", 0.2, 5.0))
    monkeypatch.setattr(turns, "_model_takes", lambda code: False)

    turn = await turns.turn_language(b"audio", "", "zz", "")

    assert (turn.code, turn.recognise_as) == ("zz", "")


@pytest.mark.asyncio
async def test_identification_never_downloads_a_model(monkeypatch):
    monkeypatch.setattr(pipeline, "loaded_whisper_pipeline", lambda: None)
    monkeypatch.setattr(recorded_model, "installed", lambda model_id: False)

    assert await turns._identify(b"audio") == ("", 0.0, 0.0)
