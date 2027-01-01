# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one recognition entry point, and what a caller that wants no text in the logs gets (#22986)."""

import asyncio
import logging
from unittest.mock import AsyncMock

import pytest

from api import voice
from voice_processing import by_choice, hallucination_filter
from voice_processing import providers as speech
from voice_processing.providers import selection

MARKER = "zanzibarmarker"
#: A bare audio tag: the silence filter discards it, whatever the language.
TAG = f"[{MARKER}]"


def _choose(monkeypatch, choice: str | None) -> None:
    monkeypatch.setattr(selection, "recognition_choice", lambda: choice)


def _local(monkeypatch, **kwargs) -> AsyncMock:
    heard = AsyncMock(**kwargs)
    monkeypatch.setattr(voice, "_transcribe_with_whisper", heard)
    return heard


def _external(monkeypatch, **kwargs) -> AsyncMock:
    sent = AsyncMock(**kwargs)
    monkeypatch.setattr(by_choice, "upload_text", sent)
    return sent


async def _recognise() -> dict:
    return await voice.recognise_clip(b"audio", "audio/wav", "en", "", "someone")


@pytest.mark.asyncio
async def test_this_server_recognises_when_it_is_the_choice(monkeypatch):
    _choose(monkeypatch, selection.LOCAL)
    heard = _local(monkeypatch, return_value={"text": "hello", "language": "en", "confidence": 0.9})
    assert (await _recognise())["text"] == "hello"
    heard.assert_awaited_once_with(b"audio", "audio/wav", "en", "")


@pytest.mark.asyncio
async def test_a_chosen_provider_that_fails_is_not_replaced_by_this_server(monkeypatch):
    _choose(monkeypatch, "deepgram")
    _external(monkeypatch, side_effect=by_choice._refusal_for(speech.PROVIDER_FAILED))
    heard = _local(monkeypatch)
    with pytest.raises(by_choice.RecognitionRefused) as refused:
        await _recognise()
    assert refused.value.code == speech.PROVIDER_FAILED
    heard.assert_not_awaited()


@pytest.mark.asyncio
async def test_this_server_failing_sends_nothing_to_a_provider(monkeypatch):
    _choose(monkeypatch, selection.LOCAL)
    send = AsyncMock()
    monkeypatch.setattr(by_choice, "_send", send)
    _local(monkeypatch, side_effect=voice.TranscriptionFailed("no", 503))
    with pytest.raises(voice.TranscriptionFailed):
        await _recognise()
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_nothing_configured_recognises_nothing(monkeypatch):
    _choose(monkeypatch, None)
    heard = _local(monkeypatch)
    with pytest.raises(by_choice.RecognitionRefused) as refused:
        await _recognise()
    assert refused.value.code == speech.NOT_CONFIGURED
    heard.assert_not_awaited()


def test_a_discarded_transcript_is_logged_as_before(caplog):
    """The control of the next test: the capture sees the text when nobody asked to leave it out."""
    caplog.set_level(logging.DEBUG)
    assert voice._drop_silence_hallucination(TAG, "en", "en") == ""
    assert MARKER in caplog.text


@pytest.mark.asyncio
async def test_a_caller_that_asks_for_no_text_gets_none_from_the_worker_thread_either(caplog):
    caplog.set_level(logging.DEBUG)
    with hallucination_filter.transcript_text_withheld():
        assert await asyncio.to_thread(voice._drop_silence_hallucination, TAG, "en", "en") == ""
    assert hallucination_filter.WITHHELD_TEXT in caplog.text
    assert MARKER not in caplog.text
