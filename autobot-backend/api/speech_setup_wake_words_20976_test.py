# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20976: the signed-in speech status names the wake words, and says when there are none to say."""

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

    answer = await speech_setup.speech_setup_status({})

    assert answer.wake_words == words


@pytest.mark.asyncio
async def test_unreadable_settings_are_unknown_not_off(monkeypatch):
    _store(monkeypatch, side_effect=WakeWordStoreUnavailable("unreadable"))

    answer = await speech_setup.speech_setup_status({})

    assert answer.wake_words is None
