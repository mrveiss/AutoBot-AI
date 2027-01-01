# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20976: the signed-in speech status names the wake words, and says when there are none to say."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import speech_setup
from services.wake_word_service import WakeWordConfig, WakeWordDetector
from services.wake_word_store import WakeWordStoreUnavailable
from voice_processing.providers import selection


def _store(monkeypatch, **refresh):
    monkeypatch.setattr(speech_setup, "wake_word_store", lambda: MagicMock(refresh=AsyncMock(**refresh)))
    monkeypatch.setattr(selection, "recognition_choice", lambda: None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("enabled", "words"), [(True, ["computer"]), (False, [])])
async def test_the_words_are_named_only_while_switched_on(monkeypatch, enabled, words):
    detector = WakeWordDetector(WakeWordConfig(enabled=enabled, wake_words=["computer"]))
    _store(monkeypatch, return_value=detector)

    answer = await speech_setup.speech_setup_status({}, wake_words=True)

    assert answer.wake_words == words


@pytest.mark.asyncio
async def test_unreadable_settings_are_unknown_not_off(monkeypatch):
    _store(monkeypatch, side_effect=WakeWordStoreUnavailable("unreadable"))

    answer = await speech_setup.speech_setup_status({}, wake_words=True)

    assert answer.wake_words is None


@pytest.mark.asyncio
async def test_the_store_is_not_read_unless_the_words_are_asked_for(monkeypatch):
    refresh = AsyncMock()
    monkeypatch.setattr(speech_setup, "wake_word_store", lambda: MagicMock(refresh=refresh))
    monkeypatch.setattr(selection, "recognition_choice", lambda: None)

    answer = await speech_setup.speech_setup_status({})

    assert answer.wake_words is None
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_store_that_does_not_answer_is_not_waited_for_and_is_said_once(monkeypatch):
    async def _never(_detector):
        await asyncio.Event().wait()

    log = MagicMock()
    _store(monkeypatch, side_effect=_never)
    monkeypatch.setattr(speech_setup, "_WORDS_WAIT_S", 0.01)
    monkeypatch.setattr(speech_setup, "logger", log)

    answers = [await speech_setup.speech_setup_status({}, wake_words=True) for _ in range(2)]

    assert [answer.wake_words for answer in answers] == [None, None]
    assert log.log.call_count == 1
