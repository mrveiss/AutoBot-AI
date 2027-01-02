# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Transcript Analysis and KB Integration API (MVA-2176, #9863).

Provides WebSocket streaming for AI analysis and per-segment KB push
endpoints on top of the transcriber recording storage (GH#9044).
"""

from typing import AsyncIterator, Dict, List

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
)
from starlette.datastructures import State
from starlette.websockets import WebSocketState

from api.schemas_transcripts import (
    AnalysisType,
    TranscriptAnalyzeRequest,
    TranscriptKBPushRequest,
    TranscriptKBPushResponse,
)
from api.ws_security import enforce_ws_origin
from auth_middleware import authenticate_websocket, get_current_user
from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS, log_client_disconnect
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import require_principal_id, resolve_principal_id
from autobot_shared.websocket_subprotocol import accept_websocket
from constants.threshold_constants import CategoryDefaults
from knowledge import get_knowledge_base
from knowledge.upload_rejections import UploadRejection
from knowledge.write_scope import server_source_type
from llm_shared.run_credentials import llm_principal_scope_for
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
    Transcript,
    analyse_parts,
    main_language,
    split_into_parts,
    time_ranges,
    whole_answer,
)
from transcriber.ai.prompts import ANALYSIS_MAX_TOKENS, get_system_prompt, language_instruction
from transcriber.deps import can_access_transcriber_row, resolve_user_id
from transcriber.export.segments import build_segment_list, missing_transcript_detail

logger = get_logger(__name__)
router = APIRouter()

# HTTPException status → WebSocket close code (RFC 6455 + app-specific 4xxx)
_WS_CLOSE_CODES = {404: 4004, 400: 1008}

# The usage record's endpoint label: the mounted route TEMPLATE, braces included on
# purpose, so spend groups by route; the recording id rides in the record's metadata.
_ANALYZE_ENDPOINT = "/api/transcripts/{transcript_id}/analyze"


async def _load_recording(state: State, transcript_id: str, caller_id: str) -> dict:
    """Fetch the transcriber recording backing a transcript id."""
    db = getattr(state, "transcriber_db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="Transcriber storage unavailable")
    try:
        recording_id = int(transcript_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Transcript not found") from None
    rec = await db.get_recording(recording_id)
    if not rec or not can_access_transcriber_row(rec, caller_id):
        raise HTTPException(status_code=404, detail="Transcript not found")
    return rec


async def _load_transcript_content(state: State, transcript_id: str, caller_id: str) -> str:
    """Build the full transcript text for a recording (segments + speakers)."""
    rec = await _load_recording(state, transcript_id, caller_id)
    if not rec["has_transcript"]:  # a failed later run leaves the earlier transcript shown
        raise HTTPException(status_code=400, detail=missing_transcript_detail(rec))
    segments = await build_segment_list(rec["id"], state.transcriber_db)
    return Transcript(segments)


def _validate_analysis_request(request: TranscriptAnalyzeRequest) -> None:
    """Reject CUSTOM analysis requests without a custom prompt."""
    if request.analysis_type == AnalysisType.CUSTOM and not request.custom_prompt:
        raise ValueError("Custom analysis requires a custom_prompt")


def _analysis_messages(transcript_content: str, request: TranscriptAnalyzeRequest) -> List[Dict[str, str]]:
    """System prompt, optional caller context, then the transcript -- each its own message.

    The answer language is the asked one, else the meeting's main language, as ``transcriber/routes/ai.py`` (#23676).

    Security: context is passed as a separate system message boundary instead of
    being concatenated into the prompt.
    """
    language = request.language or main_language(getattr(transcript_content, "segments", []))
    system_prompt = get_system_prompt(request.analysis_type.value, custom_question=request.custom_prompt)
    system_prompt = f"{system_prompt}\n{language_instruction(language)}"
    messages = [{"role": CategoryDefaults.ROLE_SYSTEM, "content": system_prompt}]
    if request.context:
        messages.append({"role": CategoryDefaults.ROLE_SYSTEM, "content": f"Context: {request.context}"})
    messages.append({"role": CategoryDefaults.ROLE_USER, "content": f"Transcript:\n\n{transcript_content}"})
    return messages


async def _analysis_tokens(transcript: str, request: TranscriptAnalyzeRequest, ask) -> AsyncIterator[str]:
    """One call for a transcript that fits; parts and a merge for a longer one, as the transcriber does (#23676)."""
    segments = getattr(transcript, "segments", [])
    parts = split_into_parts(segments)
    messages = _analysis_messages(transcript, request)
    if len(parts) <= 1:
        async for token in ask(messages):
            yield token
        return

    def ask_part(system_prompt: str, text: str):
        part_messages = _analysis_messages(text, request)
        part_messages[0]["content"] = system_prompt
        return ask(part_messages)

    async for event in analyse_parts(parts, messages[0]["content"], ask_part):
        if "missing" in event:
            yield f"[Missing from this analysis: {time_ranges(event['missing'])}]\n\n"
        if "content" in event:
            yield event["content"]


def _llm_ask(user_id: str | None, recording_id: int | None):
    """``(provider, ask)``: one streamed call to the model the user chose, recorded against them."""
    attribution = spend_attribution(user_id=user_id, endpoint=_ANALYZE_ENDPOINT, recording_id=recording_id)
    provider = chosen_llm_provider()

    def ask(messages):
        stream = get_llm_service().stream
        return whole_answer(
            stream, messages, provider_name=provider, max_tokens=ANALYSIS_MAX_TOKENS, metadata=attribution
        )

    return provider, ask


async def _stream_analysis(
    transcript_content: str,
    request: TranscriptAnalyzeRequest,
    *,
    user_id: str | None = None,
    recording_id: int | None = None,
) -> AsyncIterator[str]:
    """Stream AI analysis of a transcript; prompts and the part-by-part path are the transcriber's own.

    The transcript reaches a local model or the provider the user selected, never another external one
    (#18233); spend is recorded against ``user_id`` (#16924).
    """
    try:
        provider, ask = _llm_ask(user_id, recording_id)
        with only_external(provider):
            async for token in _analysis_tokens(transcript_content, request, ask):
                yield token
    except ChatBudgetExceeded as exc:
        yield f"\n\n[ERROR: {exc.message}]"  # the refusal text is written for the user (#16845)
    except ProviderNotAllowed as exc:
        logger.warning("Analysis refused: %s", exc)
        yield f"\n\n[ERROR: {SELECTED_MODEL_UNAVAILABLE}]"
    except Exception as e:
        # Security: Log full error but only send generic message to client
        logger.error("Analysis streaming failed: %s", e, exc_info=True)
        yield "\n\n[ERROR: Analysis failed. Please try again later.]"


async def _run_analysis_session(websocket: WebSocket, transcript_id: str, user: dict) -> None:
    """Receive one analysis request, stream the result, close the socket."""
    data = await websocket.receive_json()
    request = TranscriptAnalyzeRequest(**data)
    _validate_analysis_request(request)

    user_id = resolve_user_id(user)
    try:
        content = await _load_transcript_content(websocket.app.state, transcript_id, user_id)
    except HTTPException as exc:
        await websocket.send_json({"error": exc.detail})
        await websocket.close(code=_WS_CLOSE_CODES.get(exc.status_code, 1011))
        return

    # The gate and the spend record both key on the canonical principal id, not the transcriber's (#16845).
    spend_id = resolve_principal_id(user) or user_id
    with llm_principal_scope_for(user):
        async for chunk in _stream_analysis(content, request, user_id=spend_id, recording_id=int(transcript_id)):
            if websocket.client_state == WebSocketState.DISCONNECTED:
                break
            await websocket.send_text(chunk)

    if websocket.client_state == WebSocketState.CONNECTED:
        await websocket.close()


@router.websocket("/transcripts/{transcript_id}/analyze")
async def analyze_transcript_ws(websocket: WebSocket, transcript_id: str):
    """
    WebSocket endpoint for streaming AI analysis of transcripts.

    Protocol:
      Connect: wss://host/api/transcripts/{id}/analyze?token=<jwt>
      Client sends: {"analysis_type": "summarize", "custom_prompt": "...", "context": "..."}
      Server streams: Analysis chunks as text
      On completion: Server closes connection

    Security: Requires JWT authentication (Issue #2818 handshake-level rejection).
    """
    if not await enforce_ws_origin(websocket):
        return
    # Issue #12366: accept-then-close on rejection so the client gets a real
    # close frame (code + reason) instead of an HTTP 403 indistinguishable
    # from a missing route.
    user = await authenticate_websocket(websocket)
    if user is None:
        await accept_websocket(websocket)
        await websocket.close(code=4001, reason="Unauthorized")
        return

    await accept_websocket(websocket)

    try:
        await _run_analysis_session(websocket, transcript_id, user)
    except PEER_CLOSED_ERRORS as disconnect:
        log_client_disconnect(logger, disconnect, "analyze_transcript_ws")
    except ValueError as e:
        logger.warning("Invalid analysis request: %s", e)
        if websocket.client_state == WebSocketState.CONNECTED:
            await websocket.send_json({"error": str(e)})
            await websocket.close(code=1008)
    except Exception as e:
        logger.error("Transcript analysis WebSocket error: %s", e, exc_info=True)
        if websocket.client_state == WebSocketState.CONNECTED:
            await websocket.send_json({"error": "Internal server error"})
            await websocket.close(code=1011)


def _build_kb_metadata(request: TranscriptKBPushRequest, transcript_id: str) -> dict:
    """Build KB metadata; system fields last so clients cannot override them."""
    user_metadata = {}
    if request.speaker:
        user_metadata["speaker"] = request.speaker
    if request.confidence is not None:
        user_metadata["confidence"] = request.confidence
    if request.language:
        user_metadata["language"] = request.language
    if request.segment_start is not None:
        user_metadata["segment_start"] = request.segment_start
    if request.segment_end is not None:
        user_metadata["segment_end"] = request.segment_end

    return {
        **user_metadata,
        "source_type": "transcript",
        "transcript_id": transcript_id,
        "source": f"transcript:{transcript_id}",
        "verification_status": "unverified",
    }


@router.post("/transcripts/{transcript_id}/kb-push", response_model=TranscriptKBPushResponse)
@with_error_handling(category=ErrorCategory.DATABASE)
async def push_transcript_to_kb(
    transcript_id: str,
    request: TranscriptKBPushRequest,
    raw_request: Request,
    user: dict = Depends(get_current_user),
):
    """
    Push a transcript segment to the Knowledge Base.

    Creates a KB entry from the provided transcript segment with metadata.

    Security: Requires authentication. Verifies the backing recording
    exists and is accessible to the caller before indexing.
    """
    caller_id = resolve_user_id(user)
    await _load_recording(raw_request.app.state, transcript_id, caller_id)
    require_principal_id(user)  # a 401 rather than "failed": the entry is stored as theirs (#24070)
    from api.knowledge import _store_entry_of_caller

    try:
        kb = await get_knowledge_base()
        with server_source_type("transcript"):
            doc_id = await _store_entry_of_caller(
                raw_request, kb, request.segment_text, _build_kb_metadata(request, transcript_id), user
            )
        return TranscriptKBPushResponse(
            success=True,
            doc_id=doc_id,
            message="Transcript segment added to Knowledge Base",
        )

    except UploadRejection as refused:
        # Security: log the KB-internal reason; return only a generic message
        logger.warning("KB push rejected for transcript %s: %s", transcript_id, refused.detail)
        return TranscriptKBPushResponse(
            success=False,
            message="Failed to add to Knowledge Base",
        )

    except Exception as e:
        # Security: Log full error but only send generic message to client
        logger.error("KB push failed for transcript %s: %s", transcript_id, e, exc_info=True)
        return TranscriptKBPushResponse(
            success=False,
            message="KB push failed. Please try again later.",
        )
