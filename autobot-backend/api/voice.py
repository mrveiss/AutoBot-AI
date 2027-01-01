# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Voice/TTS and STT API endpoints.

Speech-to-text, the realtime tool list and the one-off voice clone. The synthesis and voice routes are in
``api/voice_synthesis.py``, included here so that all of ``/voice`` is one router (#24405).
"""

import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from api.queued_transcription import QUEUED_RESPONSES, queued_if_long
from api.schemas_code import VoiceListenResponse
from api.schemas_voice import VoiceTranscribeResponse
from api.voice_bundle_helpers import voice_bundle_user_id
from api.voice_consent import attested_reference
from api.voice_failures import reference_rejected, speech_failures
from api.voice_synthesis import router as synthesis_router
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.auth.permissions import Role, is_admin_role, role_value
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from services import speech_output
from services.realtime_mcp_bridge import get_realtime_bridge
from services.synthetic_audio import mark_synthetic
from services.tts_client import TTSReferenceAudioRejected

router = APIRouter()  # no router-wide gate: each route states its own (#24385)
# Separate router for Realtime MCP endpoints — authenticated users (not admin-only)
realtime_router = APIRouter()
logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Realtime MCP tool endpoints (Issue #7343)
# ---------------------------------------------------------------------------


@realtime_router.get("/realtime/tools")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_realtime_list_tools",
    error_code_prefix="VOICE",
)
async def voice_realtime_list_tools(
    current_user: dict = Depends(get_current_user),
):
    """Return MCP tools as OpenAI Realtime function-tool schemas.

    The session gets its tools from the server at the handshake (#23707); the
    frontend asks here to tell the user when the list cannot be had. Tools are
    filtered by voice bundle and the caller's RBAC role.
    """
    role = current_user.get("role", Role.USER.value)
    is_admin = is_admin_role(role)  # #12717: superadmin gets the admin realtime bridge
    bridge = await get_realtime_bridge(is_admin=is_admin)
    tools = await bridge.list_realtime_tools(user_id=voice_bundle_user_id(current_user), role=role)
    return {
        "tools": [
            {
                "type": t.type,
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            }
            for t in tools
        ]
    }


# POST /realtime/tools/call lives in api/realtime_session.py only (#18721): one handler, one scoping.


@router.post("/listen", response_model=VoiceListenResponse, dependencies=[Depends(check_admin_permission)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_listen_api",
    error_code_prefix="VOICE",
)
async def voice_listen_api(request: Request, current_user: dict = Depends(get_current_user)):
    """Listen and convert speech to text"""
    user_role = role_value(current_user.get("role"))
    security_layer = request.app.state.security_layer
    voice_interface = getattr(request.app.state, "voice_interface", None)
    if voice_interface is None:
        logger.warning("voice_listen called but voice_interface is not initialized")
        return JSONResponse(
            status_code=503,
            content={"message": "Voice interface is not available on this server."},
        )
    if not security_layer.check_permission(user_role, "allow_voice_listen"):
        security_layer.audit_log("voice_listen", user_role, "denied", {"reason": "permission_denied"})
        return JSONResponse(
            status_code=403,
            content={"message": "Permission denied to listen via voice."},
        )

    result = await voice_interface.listen_and_convert_to_text()
    if result["status"] == "success":
        security_layer.audit_log("voice_listen", user_role, "success", {"text": result["text"]})
        return {"message": "Speech recognized.", "text": result["text"]}
    else:
        security_layer.audit_log("voice_listen", user_role, "failure", {"reason": result.get("message")})
        return JSONResponse(
            status_code=500,
            content={"message": f"Speech recognition failed: {result['message']}"},
        )


# Synthesis and the voices (api/voice_synthesis.py). /clone-voice stays in this file, so it now follows them.
router.include_router(synthesis_router)


@router.post(  # Returns audio/wav Response — no Pydantic schema
    "/clone-voice",
    response_model=None,
    dependencies=[Depends(check_admin_permission)],
    responses={
        400: {"description": "No consent attestation (voice.consent_required)"},
        413: {"description": "The text is longer than one request may speak (voice.text_too_long)"},
    },
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_clone_api",
    error_code_prefix="VOICE",
)
async def voice_clone_api(
    request: Request,
    text: str = Form(...),
    reference_audio: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    consent_self: bool = Form(False),
    consent_speaker: str = Form(""),
):
    """Zero-shot voice cloning via TTS worker; the speaker's consent is attested first (#23316). Returns audio/wav."""
    security_layer = request.app.state.security_layer
    user_role = role_value(current_user.get("role"))
    if not security_layer.check_permission(user_role, "allow_voice_speak"):
        security_layer.audit_log("voice_clone", user_role, "denied", {"reason": "permission_denied"})
        return JSONResponse(
            status_code=403,
            content={"message": "Permission denied to clone voice."},
        )
    with speech_failures():
        speech_output.admit(text)  # before the upload is read
    ref_bytes, consent = await attested_reference(reference_audio, current_user, consent_self, consent_speaker)
    try:
        with speech_failures():
            content = await speech_output.cloned_wav(text, ref_bytes)
    except TTSReferenceAudioRejected as exc:
        raise reference_rejected(exc) from exc
    security_layer.audit_log("voice_clone", user_role, "success", {"text_preview": text[:50], "consent": consent})
    return Response(
        content=content,
        media_type="audio/wav",
        headers=mark_synthetic({"Content-Disposition": "attachment; filename=cloned_speech.wav"}),
    )


# ------------------------------------------------------------------
# Audio transcription via Whisper (#1030)
# ------------------------------------------------------------------

from voice_processing.hallucination_filter import is_silence_hallucination, text_for_log  # noqa: E402


def _drop_silence_hallucination(text: str, detected_lang: str, requested_lang: str) -> str:
    """Return "" when Whisper hallucinated *text* from silence. Issue #13104.

    This is the route behind hands-free and full-duplex conversation, so an
    unfiltered hallucination here becomes a phantom user turn.

    The transformers ASR pipeline reports neither a language nor a no-speech
    probability, so ``detected_lang`` is always "unknown" and the caller's
    requested language is used instead — without that fallback an unknown
    language disables the phrase tiers and the filter would be dead here.
    """
    filter_lang = detected_lang if detected_lang and detected_lang != "unknown" else (requested_lang or None)
    if not is_silence_hallucination(text, filter_lang):
        return text

    logger.info(
        "Discarded silence hallucination from /voice/transcribe: %r (language=%s)",
        text_for_log(text),
        filter_lang or "unknown",
    )
    return ""


class TranscriptionFailed(RuntimeError):
    """Whisper could not produce a transcript; ``status_code`` and the message reach the caller.

    A failure is not silence: answering 200 with ``text: ""`` made a dead model look like
    a user who said nothing (#17778).
    """

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


def _whisper_sync(pipe, audio_bytes: bytes, mime: str, language: str = "") -> dict:
    """Blocking Whisper inference for this route — call via run_inference (#1030, #23121).

    The inference itself is `media.audio.pipeline.transcribe_bytes` (#17780);
    this function is now only what is SPECIFIC to `/voice/transcribe`:

    * the silence-hallucination filter (#13104), which the media pipeline does
      not apply and must not start applying by accident;
    * this route's result field names. Its 0.0 confidence floor for empty text
      is no longer a difference: the media pipeline has used the same 0.0 since
      #18236 removed its 0.5 (#17780).
    Hence the shared inference and separate results.

    `language` is the spoken one (BCP-47); empty means auto-detect.
    """
    # Imported here, not at module scope: `repo_tests/import_hermeticity_test.py`
    # requires `api.voice` to import inertly, and reaching the media package at
    # module level pulls in a chain that writes a temp file during import. The
    # original code had this import function-local too -- that was a hermeticity
    # boundary, not laziness, and #17780 briefly mistook it for one.
    from media.audio.disk_reserve import MediaLimitError  # noqa: PLC0415
    from media.audio.pipeline import TranscriptionEngineHung, transcribe_bytes  # noqa: PLC0415

    try:
        result = transcribe_bytes(pipe, audio_bytes, mime=mime, language=language)
    except (TranscriptionEngineHung, MediaLimitError):
        raise  # each has its own answer in _transcribe_with_whisper
    except Exception as exc:
        logger.warning("Whisper transcription failed: %s", exc)
        raise TranscriptionFailed("Speech transcription failed", 500) from exc

    text = _drop_silence_hallucination(result.text, result.language, language)
    return {
        "text": text,
        "language": result.language,
        "confidence": 0.9 if text else 0.0,
    }


def _load_and_transcribe(audio_bytes: bytes, content_type: str, language: str, picks: str = "") -> dict:
    """Load Whisper (first use) and transcribe. BLOCKING -- worker thread only (#17778)."""
    from media.audio.pipeline import get_whisper_pipeline  # noqa: PLC0415 -- see _whisper_sync
    from media.audio.recorded_model import is_own_model, recorded_pipeline  # noqa: PLC0415

    pipe, _choice = recorded_pipeline(get_whisper_pipeline, picks or language)  # a language's own model (#20110)
    if not pipe:
        raise TranscriptionFailed("Speech recognition is unavailable: the Whisper model could not be loaded", 503)
    spoken = language or (picks if is_own_model(pipe, picks) else "")  # the default model identifies it itself
    result = _whisper_sync(pipe, audio_bytes, content_type, spoken)
    return result if spoken == language else {**result, "language": spoken}


async def _transcribe_with_whisper(audio_bytes: bytes, content_type: str, language: str = "", hint: str = "") -> dict:
    """Run Whisper load + transcription in a background thread (#1030, #17778).

    The first call downloads and loads the model, so the load must not run on the loop.
    A long upload is transcribed piece by piece (#23731).
    """
    from media.audio.chunked_transcription import SpeechModelNotLoadedError  # noqa: PLC0415 -- see _whisper_sync
    from media.audio.disk_reserve import MediaLimitError  # noqa: PLC0415
    from media.audio.long_upload import transcribe_if_long  # noqa: PLC0415
    from media.audio.pipeline import TranscriptionEngineHung  # noqa: PLC0415
    from media.audio.recorded_model import run_live_inference  # noqa: PLC0415
    from voice_processing.providers.unnamed_language import model_language  # noqa: PLC0415

    ct = content_type.split(";")[0].strip()
    try:
        picks = await asyncio.to_thread(model_language, language, hint)  # a model's language (#24187)
        pieced = await transcribe_if_long(audio_bytes, language, picks)
        return pieced or await run_live_inference(picks, _load_and_transcribe, audio_bytes, ct, language, picks)
    except MediaLimitError as exc:
        raise TranscriptionFailed(str(exc), exc.status_code) from exc
    except (asyncio.TimeoutError, SpeechModelNotLoadedError) as exc:
        raise TranscriptionFailed("Speech recognition is not available right now", 503) from exc
    except TranscriptionEngineHung as exc:  # #23121
        raise TranscriptionFailed("Speech recognition is not responding; a restart may be needed", 503) from exc


async def _recognised(audio_bytes: bytes, mime: str, language: str, hint: str, previous: str | None) -> dict:
    """The transcript by the chosen engine. *previous* is None except for a voice turn (#20113)."""
    from voice_processing import by_choice, conversation_language  # noqa: PLC0415 -- see _whisper_sync

    turn, local = None, language
    if previous is not None:
        turn = await conversation_language.turn_language(audio_bytes, language, previous, hint)
        local = turn.recognise_as
    # None: this server is chosen. A provider is given the turn, not ``local``: a language nobody said is only a hint.
    result = await by_choice.clip_result(audio_bytes, language, hint, turn)
    result = result or await _transcribe_with_whisper(audio_bytes, mime, local, hint)
    return {**result, **turn.fields()} if turn else result


async def _recognised_so_far(audio_bytes: bytes, mime: str, language: str) -> dict | None:
    """*audio_bytes* by this server's loaded model; it loads nothing and sends nothing anywhere."""
    from media.audio.pipeline import loaded_whisper_pipeline, run_inference  # noqa: PLC0415 -- see _whisper_sync
    from voice_processing import by_choice  # noqa: PLC0415

    pipe = loaded_whisper_pipeline()
    if pipe is None or await by_choice.chosen_provider() is not None:
        return None
    return await run_inference(_whisper_sync, pipe, audio_bytes, mime, language)


async def recognise_clip(
    audio_bytes: bytes,
    content_type: str,
    language: str,
    language_hint: str,
    user_id: str | None,
    previous_language: str | None = None,
    *,
    partial: bool = False,
) -> dict | None:
    """The one recognition entry point of ``/transcribe`` and the live audio channel (#22986).

    *previous_language* is None except for a voice turn. *user_id* says whose speech this is. Nothing here uses it
    yet: this is the one place for what is set per caller, such as the speech terms of #20099 (another branch).

    *partial*: a guess at speech still going on. It is made on this server or not at all: None when a provider is
    chosen or the model is not loaded.
    """
    if partial:
        return await _recognised_so_far(audio_bytes, content_type, language)
    return await _recognised(audio_bytes, content_type, language, language_hint, previous_language)


@router.post(
    "/transcribe",
    response_model=VoiceTranscribeResponse,
    response_model_exclude_unset=True,
    responses=QUEUED_RESPONSES,
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_transcribe_api",
    error_code_prefix="VOICE",
)
async def voice_transcribe_api(
    request: Request,
    audio: UploadFile = File(...),
    language: str = Form(""),
    language_hint: str = Form(""),  # the page's language: never the spoken one (providers/unnamed_language.py)
    voice_turn: bool = Form(False),  # a turn of a voice conversation: its one language is decided here (#20113)
    previous_language: str = Form(""),  # of the chat's last voice turn
    keep_if_long: bool = Form(True),  # off: a clip that still needs the wake word (#20976)
    current_user: dict = Depends(get_current_user),
):
    """Transcribe audio to text by the chosen engine (#1030, #24187); *language* is the spoken one, empty = none."""
    security_layer = request.app.state.security_layer
    user_role = role_value(current_user.get("role"))
    if not security_layer.check_permission(user_role, "allow_voice_listen"):
        return JSONResponse(
            status_code=403,
            content={"text": "", "error": "Permission denied."},
        )

    # Function-local: the media package import chain is not inert (see _whisper_sync).
    from voice_processing import by_choice  # noqa: PLC0415

    await by_choice.chosen_provider()  # "not configured" is answered before anything is read or queued
    from media.audio.upload_limits import judged_mime, read_capped_audio  # noqa: PLC0415

    audio_bytes = await read_capped_audio(audio, name_from_mime=audio.content_type or "audio/webm")
    if not audio_bytes:
        return JSONResponse(
            status_code=400,
            content={"text": "", "error": "Empty audio file."},
        )

    keep = keep_if_long is not False
    if queued := await queued_if_long(request, current_user, audio_bytes, audio.filename, language, keep):
        return queued
    previous = previous_language if voice_turn is True else None
    try:
        speaker = current_user.get("user_id") or current_user.get("username")
        result = await recognise_clip(audio_bytes, judged_mime(audio), language, language_hint, speaker, previous)
    except TranscriptionFailed as exc:
        security_layer.audit_log("voice_transcribe", user_role, "failure", {"reason": str(exc)})
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    security_layer.audit_log(
        "voice_transcribe",
        user_role,
        "success",
        {"text_preview": result.get("text", "")[:50]},
    )
    return result
