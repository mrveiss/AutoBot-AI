# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/routes/ai.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Streaming AI analysis route, and the stored results.

Streams through ``LLMService.stream()``, which records the spend against the caller and the recording
(#16924). The transcript reaches a local model or the provider the user selected, never another external one.
"""

import json
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from autobot_shared.logging_manager import get_logger
from constants.threshold_constants import CategoryDefaults
from llm_shared.run_credentials import llm_principal_scope
from services.chat_budget_gate import ChatBudgetExceeded
from services.llm_fallback_chain import (
    SELECTED_MODEL_UNAVAILABLE,
    ProviderNotAllowed,
    chosen_llm_provider,
    only_external,
)
from services.llm_service import get_llm_service
from services.llm_usage_recording import spend_attribution
from transcriber.ai.context import (
    analyse_parts,
    build_context,
    fingerprint,
    main_language,
    split_into_parts,
    whole_answer,
)
from transcriber.ai.prompts import ANALYSIS_MAX_TOKENS, get_system_prompt, language_instruction
from transcriber.database import Database
from transcriber.deps import authenticate, caller_can_access, caller_principal_of, get_transcriber_db_from_request
from transcriber.export.segments import build_segment_list, joined_segments
from transcriber.models import AiAskRequest

logger = get_logger(__name__)
router = APIRouter(tags=["transcriber-ai"], dependencies=[Depends(authenticate)])

# The usage record's endpoint label: the full mounted route TEMPLATE (api.transcriber
# mounts this router under /transcriber, and the app prefixes /api), braces included on
# purpose, so spend groups by route; the recording id rides in the record's metadata.
_ASK_ENDPOINT = "/api/transcriber/recordings/{recording_id}/ai/ask"
#: Analyses kept with the recording; a custom question is answered and not kept.
_STORED_ACTIONS = ("summarize", "key_facts", "protocol")


def _ask_messages(system_prompt: str, context: str) -> List[Dict[str, str]]:
    """The chat messages for one ask: the action's system prompt, then the transcript."""
    return [
        {"role": CategoryDefaults.ROLE_SYSTEM, "content": system_prompt},
        {"role": CategoryDefaults.ROLE_USER, "content": f"Transcript:\n\n{context}"},
    ]


async def _owned_recording(recording_id: int, request: Request, db: Database):
    rec = await db.get_recording(recording_id)
    if not rec or not caller_can_access(rec, request):
        raise HTTPException(404, "Recording not found")
    return rec


def _asker(attribution: dict, provider: str):
    """The LLM path for every call of one ask, all recorded against the same caller and recording."""

    def ask(system_prompt: str, context: str):
        messages = _ask_messages(system_prompt, context)
        stream = get_llm_service().stream
        return whole_answer(
            stream, messages, provider_name=provider, max_tokens=ANALYSIS_MAX_TOKENS, metadata=attribution
        )

    return ask


async def _events(segments: list[dict], system_prompt: str, ask):
    """One call for a transcript that fits, parts and a merge for a longer one."""
    parts = split_into_parts(segments)
    if len(parts) > 1:
        async for event in analyse_parts(parts, system_prompt, ask):
            yield event
        return
    async for chunk in ask(system_prompt, build_context(segments)):
        yield {"content": chunk}


async def _keep_result(events, save):
    """Pass events through; hand the finished result to ``save``."""
    content, missing = [], []
    async for event in events:
        content.append(event.get("content", ""))
        missing = event.get("missing", missing)
        yield event
    await save("".join(content), missing)


def _saver(db: Database, recording_id: int, action: str, language: str | None, segments: list[dict]):
    async def save(content: str, missing: list) -> None:
        if action in _STORED_ACTIONS and segments and content.strip():
            await db.save_analysis(recording_id, action, language, content, missing, fingerprint(segments))

    return save


async def _sse(events, principal: tuple, recording_id: int, provider: str):
    try:
        with llm_principal_scope(*principal), only_external(provider):
            async for event in events:
                yield f"data: {json.dumps(event)}\n\n"
    except ChatBudgetExceeded as exc:
        yield f"data: {json.dumps({'error': exc.message, **exc.detail})}\n\n"
    except ProviderNotAllowed as exc:
        logger.warning("AI analysis refused for recording=%s: %s", recording_id, exc)
        yield f"data: {json.dumps({'error': SELECTED_MODEL_UNAVAILABLE})}\n\n"
    except Exception:
        logger.exception("AI analysis failed for recording=%s", recording_id)
        yield f"data: {json.dumps({'error': 'AI analysis failed'})}\n\n"
    yield "data: [DONE]\n\n"


@router.post("/recordings/{recording_id}/ai/ask")
async def ai_ask(
    recording_id: int,
    body: AiAskRequest,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
):
    await _owned_recording(recording_id, request, db)
    segments = await build_segment_list(recording_id, db)
    language = getattr(body, "language", None) or main_language(segments)
    system_prompt = get_system_prompt(body.action, custom_question=body.custom_question)
    system_prompt = f"{system_prompt}\n{language_instruction(language)}"

    principal_id, org_id = caller_principal_of(request)
    attribution = spend_attribution(user_id=principal_id, endpoint=_ASK_ENDPOINT, recording_id=recording_id)
    provider = chosen_llm_provider()
    events = _events(segments, system_prompt, _asker(attribution, provider))
    events = _keep_result(events, _saver(db, recording_id, body.action, language, segments))
    return StreamingResponse(
        _sse(events, (principal_id, org_id), recording_id, provider), media_type="text/event-stream"
    )


@router.get("/recordings/{recording_id}/ai/results")
async def ai_results(
    recording_id: int,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
):
    """Stored analyses, each marked outdated when the transcript changed since it was written."""
    await _owned_recording(recording_id, request, db)
    transcript, analyses = await db.read_transcript_and_analyses(recording_id)
    current = fingerprint(joined_segments(*transcript))
    return [{**row, "outdated": row.pop("fingerprint") != current} for row in analyses]
