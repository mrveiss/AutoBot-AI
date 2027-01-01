# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What an external provider is told for a voice turn (#20113): a language nobody said is only a hint."""

import contextlib
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from voice_processing import by_choice
from voice_processing import providers as speech
from voice_processing.conversation_language import CARRIED, PREFERENCE, SPOKEN, VoiceTurnLanguage
from voice_processing.providers import selection


@pytest.fixture
def send(monkeypatch):
    """``send(turn, takes, detects, language="", hint="lv")`` -> the language the provider was sent."""
    registry = AsyncMock()
    registry.transcribe_with_fallback.return_value = speech.ProviderTranscription(
        None, [speech.TranscriptSegment("said", 0.0, 1.0, 0.9)]
    )
    monkeypatch.setattr(speech, "get_speech_provider_registry", lambda: registry)
    monkeypatch.setattr(selection, "recognition_choice", lambda: "deepgram")
    monkeypatch.setattr(by_choice, "configured_speech_language", lambda: None)
    monkeypatch.setattr(by_choice, "_heard_language", AsyncMock(side_effect=AssertionError("identified twice")))

    @contextlib.asynccontextmanager
    async def decoded(data, target_rate=16_000):
        yield np.zeros(160, dtype=np.float32)

    monkeypatch.setattr("media.audio.decode.decoded_audio", decoded)

    async def run(turn, takes, detects, language="", hint="lv"):
        offered = set(takes) | ({speech.AUTO_LANGUAGE} if detects else set())
        registry.get_all_providers = MagicMock(side_effect=lambda code: [code] if code in offered else [])
        await by_choice.clip_result(b"audio", language, hint, turn)
        return registry.transcribe_with_fallback.await_args.args[1]

    return run


_HINTED = [
    VoiceTurnLanguage("lv", PREFERENCE, "en", "lv"),
    VoiceTurnLanguage("lv", CARRIED, "en", "lv"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", _HINTED, ids=["preferred", "carried"])
async def test_a_hint_the_provider_lacks_is_not_sent(send, turn):
    assert await send(turn, takes={"en"}, detects=False) == "en"


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", _HINTED, ids=["preferred", "carried"])
async def test_a_provider_that_detects_is_given_no_hint(send, turn):
    assert await send(turn, takes={"en", "lv"}, detects=True) == speech.AUTO_LANGUAGE


@pytest.mark.asyncio
async def test_a_provider_that_needs_a_language_gets_the_carried_one_it_takes(send):
    assert await send(_HINTED[1], takes={"en", "lv"}, detects=False) == "lv"


@pytest.mark.asyncio
async def test_a_language_the_audio_decided_is_sent(send):
    assert await send(VoiceTurnLanguage("en", SPOKEN, "en", "en"), takes={"en", "lv"}, detects=True) == "en"


@pytest.mark.asyncio
@pytest.mark.parametrize("detects, sent", [(True, speech.AUTO_LANGUAGE), (False, "lv")])
async def test_a_heard_language_the_provider_lacks_does_not_lose_the_words(send, detects, sent):
    turn = VoiceTurnLanguage("et", SPOKEN, "et", "et")

    assert await send(turn, takes={"lv"}, detects=detects) == sent


@pytest.mark.asyncio
async def test_a_language_the_person_named_is_sent_as_named(send):
    turn = VoiceTurnLanguage("et", "named", "", "et")

    assert await send(turn, takes={"en"}, detects=True, language="et") == "et"
