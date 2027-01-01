# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Live and recorded speech are recognised with the terms of the user they belong to (#20099)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from api.voice import voice_transcribe_api
from media.audio import term_hint
from services import user_speech_terms
from transcriber.orchestrator import TranscriberOrchestrator

_LISTS = {"caller": ["Zorblat"], "owner": ["Quennix"]}


@pytest.fixture(autouse=True)
def lists(monkeypatch):
    async def read(user_id):
        return _LISTS.get(user_id, [])

    monkeypatch.setattr(user_speech_terms, "read_terms", read)


async def _transcribe(monkeypatch, *, external: dict | None) -> tuple[AsyncMock, list]:
    """One clip through the route; the terms in force when this server's engine is asked, and the provider call."""
    engine_saw: list = []

    async def local(*_args):
        engine_saw.append(term_hint._TERMS.get())
        return {"text": "what was said", "language": "en", "confidence": 0.9}

    provider = AsyncMock(return_value=external)
    monkeypatch.setattr("voice_processing.by_choice.chosen_provider", AsyncMock(return_value=None))
    monkeypatch.setattr("voice_processing.by_choice.clip_result", provider)
    monkeypatch.setattr("media.audio.upload_limits.read_capped_audio", AsyncMock(return_value=b"clip"))
    monkeypatch.setattr("media.audio.upload_limits.judged_mime", lambda audio: "audio/wav")
    monkeypatch.setattr("api.voice.queued_if_long", AsyncMock(return_value=None))
    monkeypatch.setattr("api.voice._transcribe_with_whisper", local)
    await voice_transcribe_api(
        request=MagicMock(), audio=MagicMock(), language="", language_hint="", current_user={"user_id": "caller"}
    )
    return provider, engine_saw


@pytest.mark.asyncio
async def test_live_speech_uses_the_callers_terms(monkeypatch):
    _, engine_saw = await _transcribe(monkeypatch, external=None)
    assert engine_saw == [("Zorblat",)]
    assert term_hint._TERMS.get() == ()


@pytest.mark.asyncio
async def test_an_external_provider_is_not_handed_the_terms(monkeypatch):
    answer = {"text": "what was said", "language": "en", "confidence": 0.9}
    provider, engine_saw = await _transcribe(monkeypatch, external=answer)
    provider.assert_awaited_once_with(b"clip", "", "")
    assert engine_saw == []


@pytest.mark.asyncio
async def test_a_background_run_uses_the_recording_owners_terms(monkeypatch):
    db = AsyncMock()
    db.get_recording.return_value = {"id": 1, "status": "pending", "run_id": None, "user_id": "owner"}
    db.claim_run.return_value = 7
    orchestrator = TranscriberOrchestrator(db=db)
    seen: list = []

    async def run(recording, run_id):
        seen.append(term_hint._TERMS.get())
        return {}

    monkeypatch.setattr(orchestrator, "_run", run)
    await orchestrator.process_recording(1)
    assert seen == [("Quennix",)]
    assert term_hint._TERMS.get() == ()
