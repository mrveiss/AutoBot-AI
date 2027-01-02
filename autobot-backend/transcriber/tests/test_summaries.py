# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/tests/test_summaries.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Long transcripts are analysed whole, and the result is stored, dated and exported (#23676)."""

import io
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from docx import Document
from fastapi import HTTPException

from api import transcripts
from api.schemas_transcripts import AnalysisType, TranscriptAnalyzeRequest
from llm_shared.allowed_providers import only_allowed
from services.llm_fallback_chain import (
    SELECTED_MODEL_UNAVAILABLE,
    ProviderNotAllowed,
    only_external,
    resolve_attempt_provider,
)
from transcriber import database
from transcriber.ai.context import Transcript, fingerprint, main_language
from transcriber.database import Database
from transcriber.export.segments import build_segment_list
from transcriber.models import AiAskRequest, TranscriberExportRequest
from transcriber.routes import ai
from transcriber.routes.export import export_recording

_DECISION = "we decided to replace the pump"


@pytest_asyncio.fixture
async def db(tmp_path):
    store = Database(str(tmp_path / "t.db"))
    await store.connect()
    yield store
    await store.close()


async def _recording(db, lines: int = 120) -> int:
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "a.wav", "/tmp/a.wav", "u1")
    speaker = await db.create_speaker(rid, "A", "Speaker A", "lv")
    for index in range(lines):
        text = _DECISION if index == lines - 1 else f"point {index} " + "x" * 40
        await db.create_segment(rid, speaker, float(index), index + 0.5, text)
    return rid


def _model(monkeypatch, fail_on: str | None = None) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    async def stream(messages, **_kwargs):
        system, user = messages[0]["content"], messages[1]["content"]
        calls.append((system, user))
        if fail_on and fail_on in user and "one part of a longer one" in system:
            raise RuntimeError("model unavailable")
        # A part answers from the transcript line; the merge call answers from the parts' replies.
        yield "decision: pump" if _DECISION in user or "decision: pump" in user else "nothing decided"

    monkeypatch.setattr(ai, "get_llm_service", lambda: MagicMock(stream=stream))
    monkeypatch.setenv("AUTOBOT_TRANSCRIPT_PART_CHARS", "2000")
    return calls


def _as(user: str):
    return SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=user, is_admin=False)))


async def _ask(db, rid: int, language: str | None = None) -> list[dict]:
    response = await ai.ai_ask(rid, AiAskRequest(action="summarize", language=language), _as("u1"), db)
    body = "".join([chunk async for chunk in response.body_iterator])
    lines = [line[6:] for line in body.splitlines() if line.startswith("data: ")]
    return [json.loads(line) for line in lines if line != "[DONE]"]


@pytest.mark.asyncio
async def test_every_part_of_a_long_transcript_reaches_the_model(db, monkeypatch):
    calls = _model(monkeypatch)
    rid = await _recording(db)

    await _ask(db, rid)

    parts = [user for system, user in calls if "one part of a longer one" in system]
    assert len(parts) > 2
    sent = "\n".join(parts)
    assert all(f"point {index} " in sent for index in range(119))
    assert _DECISION in parts[-1]
    assert "decision: pump" in (await db.list_analyses(rid))[0]["content"]


def _cut_by_our_limit(monkeypatch, module) -> None:
    async def stream(_messages, *, usage_sink, **_kwargs):
        yield "half a summ"
        usage_sink["done_reason"] = "incomplete"

    monkeypatch.setattr(module, "get_llm_service", lambda: MagicMock(stream=stream))


@pytest.mark.asyncio
async def test_an_answer_cut_by_the_size_limit_is_an_error_and_is_not_stored(db, monkeypatch):
    _cut_by_our_limit(monkeypatch, ai)
    rid = await _recording(db, lines=2)

    events = await _ask(db, rid)

    assert events[-1] == {"error": "AI analysis failed"}
    assert await db.list_analyses(rid) == []


@pytest.mark.asyncio
async def test_the_analyze_socket_says_so_when_the_size_limit_cut_the_answer(monkeypatch):
    _cut_by_our_limit(monkeypatch, transcripts)
    request = TranscriptAnalyzeRequest(analysis_type=AnalysisType.SUMMARIZE)

    sent = [token async for token in transcripts._stream_analysis("A: hi", request, user_id="u1")]

    assert sent == ["half a summ", "\n\n[ERROR: Analysis failed. Please try again later.]"]


@pytest.mark.asyncio
async def test_a_failed_part_names_the_missing_time_range(db, monkeypatch):
    _model(monkeypatch, fail_on="point 0 ")
    rid = await _recording(db)

    events = await _ask(db, rid)

    missing = next(e["missing"] for e in events if "missing" in e)
    assert len(missing) == 1 and missing[0][0] == 0.0 and missing[0][1] > 0
    assert (await db.list_analyses(rid))[0]["missing"] == missing


@pytest.mark.asyncio
async def test_the_answer_is_in_the_meetings_language_unless_another_is_chosen(db, monkeypatch):
    calls = _model(monkeypatch)
    rid = await _recording(db, lines=2)

    await _ask(db, rid)
    await _ask(db, rid, language="de")

    assert "code 'lv'" in calls[0][0] and "code 'de'" in calls[1][0]
    assert "[Name, HH:MM:SS]" in calls[0][0]
    assert main_language([]) is None


@pytest.mark.asyncio
async def test_a_stored_result_is_marked_outdated_after_an_edit(db, monkeypatch):
    _model(monkeypatch)
    rid = await _recording(db, lines=2)
    await _ask(db, rid)
    assert (await ai.ai_results(rid, _as("u1"), db))[0]["outdated"] is False

    segment = (await db.list_segments(rid))[0]
    await db.update_segment_text(segment["id"], "corrected", expected_text=segment["text"])

    assert (await ai.ai_results(rid, _as("u1"), db))[0]["outdated"] is True
    with pytest.raises(HTTPException) as refused:
        await ai.ai_results(rid, _as("u2"), db)
    assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_a_stored_summary_is_exported_on_its_own_or_with_the_transcript(db, monkeypatch):
    _model(monkeypatch)
    rid = await _recording(db, lines=2)
    await _ask(db, rid)

    async def text(**options) -> str:
        body = TranscriberExportRequest(format="docx", summary="summarize", **options)
        response = await export_recording(rid, body, _as("u1"), db)
        return "\n".join(p.text for p in Document(io.BytesIO(response.body)).paragraphs)

    alone = await text(include_transcript=False)
    together = await text()

    assert "decision: pump" in alone and _DECISION not in alone
    assert "decision: pump" in together and _DECISION in together


@pytest.mark.asyncio
async def test_an_unreachable_local_model_never_falls_over_to_an_unselected_external_one():
    """owner ruling of 2026-10-30/31 (#18229): private content leaves only to a provider the user selected."""
    reached = []

    class _Registry:
        async def get_provider_for_request(self, **_kwargs):
            return MagicMock(provider_name="openai", stream_completion=reached.append)

    with only_external("ollama"), pytest.raises(ProviderNotAllowed, match="openai"):
        await resolve_attempt_provider(_Registry(), "ollama", None)
    with only_external("openai"):
        assert (await resolve_attempt_provider(_Registry(), "openai", None))[0].provider_name == "openai"
    assert not reached


@pytest.mark.asyncio
async def test_the_analyze_socket_reads_every_part_too(db, monkeypatch):
    calls: list[str] = []

    async def stream(messages, **_kwargs):
        calls.append(messages[-1]["content"])
        yield "decision: pump"

    monkeypatch.setattr(transcripts, "get_llm_service", lambda: MagicMock(stream=stream))
    monkeypatch.setenv("AUTOBOT_TRANSCRIPT_PART_CHARS", "2000")
    rid = await _recording(db)
    content = Transcript(await build_segment_list(rid, db))
    request = TranscriptAnalyzeRequest(analysis_type=AnalysisType.SUMMARIZE)

    tokens = [t async for t in transcripts._stream_analysis(content, request, user_id="u1", recording_id=rid)]

    assert len(calls) > 3 and any(_DECISION in sent for sent in calls)
    assert "decision: pump" in "".join(tokens)


@pytest.mark.asyncio
async def test_an_export_says_when_the_summary_is_outdated(db, monkeypatch):
    _model(monkeypatch)
    rid = await _recording(db, lines=2)
    await _ask(db, rid)
    segment = (await db.list_segments(rid))[0]
    await db.update_segment_text(segment["id"], "corrected", expected_text=segment["text"])

    body = TranscriberExportRequest(format="docx", summary="summarize", include_transcript=False)
    response = await export_recording(rid, body, _as("u1"), db)

    text = "\n".join(p.text for p in Document(io.BytesIO(response.body)).paragraphs)
    assert "changed after this text was written" in text


class _OnlyExternalUp:
    """The selected local model is down and the registry's answer is an external service nobody selected."""

    async def get_provider_for_request(self, **_kwargs):
        return MagicMock(provider_name="openai")


def _service_over(registry, sent: list):
    async def stream(messages, *, provider_name=None, **_kwargs):
        provider, _failure = await resolve_attempt_provider(registry, provider_name, None)
        sent.append(provider.provider_name)
        yield "summary"

    return lambda: MagicMock(stream=stream)


@pytest.mark.asyncio
async def test_the_summary_route_refuses_an_unselected_external_fallback(db, monkeypatch):
    sent: list = []
    monkeypatch.setattr(ai, "get_llm_service", _service_over(_OnlyExternalUp(), sent))
    monkeypatch.setattr(ai, "chosen_llm_provider", lambda: "ollama")
    rid = await _recording(db, lines=2)

    events = await _ask(db, rid)

    assert not sent and {"error": SELECTED_MODEL_UNAVAILABLE} in events


@pytest.mark.asyncio
async def test_the_analyze_socket_refuses_an_unselected_external_fallback(db, monkeypatch):
    sent: list = []
    monkeypatch.setattr(transcripts, "get_llm_service", _service_over(_OnlyExternalUp(), sent))
    monkeypatch.setattr(transcripts, "chosen_llm_provider", lambda: "ollama")
    rid = await _recording(db, lines=2)
    content = Transcript(await build_segment_list(rid, db))
    request = TranscriptAnalyzeRequest(analysis_type=AnalysisType.SUMMARIZE)
    out: list = []

    async for token in transcripts._stream_analysis(content, request, user_id="u1", recording_id=rid):
        out.append(token)

    assert not sent and SELECTED_MODEL_UNAVAILABLE in "".join(out)


@pytest.mark.asyncio
async def test_a_disallowed_candidate_is_left_out_so_an_allowed_local_one_is_still_tried():
    class _Chain:
        async def get_provider_for_request(self, **_kwargs):
            names = only_allowed(["openai", "vllm"])
            return MagicMock(provider_name=names[0]) if names else None

    with only_external("ollama"):
        provider, _ = await resolve_attempt_provider(_Chain(), "ollama", None)

    assert provider.provider_name == "vllm"


def test_a_moved_boundary_makes_a_summary_outdated():
    seg = {"speaker_name": "A", "start": 10.1, "end": 11.0, "text": "same"}
    assert len({fingerprint([seg]), fingerprint([{**seg, "start": 10.9}]), fingerprint([{**seg, "end": 11.5}])}) == 3


def test_a_language_is_named_only_when_all_speakers_share_it():
    spoken = [{"speaker_language": code} for code in ("lv", "lv")]
    assert main_language(spoken) == "lv"
    assert main_language([*spoken, {"speaker_language": None}]) is None  # that one may say the most
    assert main_language([*spoken, {"speaker_language": "ru"}]) is None


def test_the_hosted_inference_service_is_not_taken_for_a_local_model():
    with only_external("openai"):
        assert only_allowed(["huggingface", "ollama", "openai"]) == ["ollama", "openai"]
    with only_external("huggingface"):
        assert only_allowed(["huggingface"]) == ["huggingface"]


@pytest.mark.asyncio
async def test_a_correction_between_the_two_reads_does_not_mark_a_fresh_analysis_outdated(db, monkeypatch):
    """The transcript and its analyses are read as of one moment, so the pair always belongs together."""
    _model(monkeypatch)
    rid = await _recording(db)
    await _ask(db, rid)
    read = database.shown_segments

    async def then_corrected(conn, recording_id, limit, offset):
        rows = await read(conn, recording_id, limit, offset)
        monkeypatch.setattr(database, "shown_segments", read)
        first = rows[0]
        await db.update_segment_text(first["id"], "corrected", expected_text=first["text"])
        await _ask(db, rid)  # an analysis of the corrected text replaces the first one
        return rows

    monkeypatch.setattr(database, "shown_segments", then_corrected)
    assert [row["outdated"] for row in await ai.ai_results(rid, _as("u1"), db)] == [False]
    assert [row["outdated"] for row in await ai.ai_results(rid, _as("u1"), db)] == [False]  # and after it


@pytest.mark.parametrize("asked, answered_in", [(None, "lv"), ("de", "de")])
def test_the_websocket_analysis_answers_in_the_meetings_language_or_the_asked_one(asked, answered_in):
    transcript = Transcript([{"start": 0.0, "end": 1.0, "speaker_name": "A", "text": "x", "speaker_language": "lv"}])
    request = TranscriptAnalyzeRequest(analysis_type=AnalysisType.SUMMARIZE, language=asked)

    system = transcripts._analysis_messages(transcript, request)[0]["content"]

    assert f"ISO 639 code '{answered_in}'" in system
