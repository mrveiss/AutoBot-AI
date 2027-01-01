# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24219: the administrator allows the browser's own recogniser with the recognition choice; by default not."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import speech_setup
from voice_processing.providers import selection


@pytest.fixture
def choice_file(tmp_path, monkeypatch):
    path = tmp_path / "speech_recognition.json"
    monkeypatch.setattr(selection, "_choice_path", lambda: path)
    monkeypatch.setattr(selection, "_record_path", lambda: tmp_path / "speech_recognition.taken_over")
    monkeypatch.setattr(selection, "list_available_providers", lambda: [])
    monkeypatch.setattr(speech_setup, "audit_log_from_request", AsyncMock())
    return path


async def _save(**body):
    return await speech_setup.choose_speech_recognition(speech_setup.SpeechChoice(**body), MagicMock())


async def _allowed() -> bool:
    return (await speech_setup.speech_setup_status({})).browser_recogniser_allowed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        '{"asr_provider": "none"}',  # saved before the field existed
        '{"asr_provider": "none", "browser_recogniser_allowed": "true"}',
        "not json",
        "[]",
        None,
    ],
)
async def test_anything_but_a_saved_true_is_not_allowed(choice_file, content):
    if content is not None:
        await asyncio.to_thread(choice_file.write_text, content, encoding="utf-8")

    assert await _allowed() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [None, "local", "deepgram"])
async def test_the_switch_is_saved_beside_the_choice_and_told_to_the_web_app(choice_file, choice):
    answer = await _save(choice=choice, browser_recogniser_allowed=True)

    assert answer.browser_recogniser_allowed is True
    assert (await speech_setup.read_speech_setup()).browser_recogniser_allowed is True
    assert await _allowed() is True
    saved = json.loads(await asyncio.to_thread(choice_file.read_text, encoding="utf-8"))
    assert saved["browser_recogniser_allowed"] is True
    assert selection.recognition_choice() == choice


@pytest.mark.asyncio
async def test_a_save_that_does_not_name_it_keeps_it_and_false_withdraws_it(choice_file):
    await _save(choice="local", browser_recogniser_allowed=True)

    await _save(choice="deepgram")
    assert await _allowed() is True

    await _save(choice="deepgram", browser_recogniser_allowed=False)
    assert await _allowed() is False


@pytest.mark.asyncio
async def test_the_audit_entry_says_what_was_saved(choice_file):
    await _save(choice="local", browser_recogniser_allowed=True)

    details = speech_setup.audit_log_from_request.await_args.kwargs["details"]
    assert details == {"browser_recogniser_allowed": True}
