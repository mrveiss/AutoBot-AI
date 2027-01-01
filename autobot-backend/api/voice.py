# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Voice/TTS and STT API endpoints.

Handles audio file upload for speech-to-text and text-to-speech synthesis,
bridging the FastAPI layer with the TTS/STT backend services.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse

from api.queued_transcription import QUEUED_RESPONSES, queued_if_long
from api.schemas_agent import VoiceCreateResponse
from api.schemas_code import (
    VoiceDeleteResponse,
    VoiceListenResponse,
    VoiceTranscribeResponse,
)
from api.voice_bundle_helpers import voice_bundle_user_id
from api.voice_consent import attested_reference
from api.voice_failures import reference_rejected, speech_failures, with_first_chunk
from auth_middleware import check_admin_permission, get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth.permissions import Role, is_admin_role, role_value
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from integrations.capability_registry import TTS, get_capability_registry
from services.personality_service import resolve_voice_id
from services.realtime_mcp_bridge import get_realtime_bridge
from services.synthetic_audio import mark_synthetic, mark_wav_synthetic
from services.tts_client import VOICE_IN_USE_CODE, TTSReferenceAudioRejected, TTSVoiceInUse
from services.tts_client import get_tts_client as _canonical_tts_client


def resolve_tts_provider():
    """Resolve the TTS provider through the CapabilityRegistry (#22270).

    Falls back to the canonical client when the registry holds no TTS provider.
    """
    impls = get_capability_registry().resolve(TTS)
    return impls[0] if impls else _canonical_tts_client()


router = APIRouter(
    dependencies=[Depends(check_admin_permission)],
)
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


# #13215: chunked audio wire format for the HTTP synthesis routes.
#
# The worker emits independently-decodable ~250ms mini-WAVs; concatenating them
# into one audio/wav body would be undecodable (only the first RIFF header is
# valid), so a streamed response repeats ``[4-byte big-endian length][WAV]``
# instead — the same framing the worker itself uses, forwarded unchanged. The
# header below lets a client confirm the framing rather than infer it.
AUDIO_STREAM_MEDIA_TYPE = "application/octet-stream"
AUDIO_STREAM_FRAMING_HEADER = "X-Audio-Framing"
AUDIO_STREAM_FRAMING = "length-prefixed-wav"


async def _framed_audio_chunks(text: str, voice_id: str, language: str) -> AsyncIterator[bytes]:
    """Yield length-prefixed WAV chunks as the worker produces them.

    A stream the worker cannot finish raises ``TTSStreamFailed`` (#23372); past the 200 that aborts the chunked
    body, so the browser's reader rejects instead of taking a cut reply for complete.
    """
    tts = resolve_tts_provider()
    async with aclosing(tts.stream_or_synthesize(text, voice_id=voice_id, language=language)) as stream:
        async for chunk in stream:
            if chunk:  # an empty clip is no audio, and framed it would read as some (#19866)
                marked = mark_wav_synthetic(chunk)
                yield len(marked).to_bytes(4, "big") + marked


async def _synthesized_audio_response(req: Request, text: str, voice_id: str, language: str, stream: bool) -> Response:
    """Return synthesized speech, chunk-by-chunk when the caller opts in (#13215).

    Without ``stream`` the response is the whole-utterance ``audio/wav`` blob
    every existing caller expects, so time-to-first-byte equals total synthesis
    time. With it, bytes leave as soon as the worker produces them.
    """
    resolved_voice = resolve_voice_id(voice_id, language)
    with speech_failures():
        if stream:
            return StreamingResponse(
                await with_first_chunk(_framed_audio_chunks(text, resolved_voice, language), req.is_disconnected),
                media_type=AUDIO_STREAM_MEDIA_TYPE,
                headers=mark_synthetic({AUDIO_STREAM_FRAMING_HEADER: AUDIO_STREAM_FRAMING}),
            )
        wav_bytes = await resolve_tts_provider().synthesize(text, voice_id=resolved_voice, language=language)
        content = mark_wav_synthetic(wav_bytes)
    return Response(
        content=content,
        media_type="audio/wav",
        headers=mark_synthetic({"Content-Disposition": "attachment; filename=speech.wav"}),
    )


@router.post("/listen", response_model=VoiceListenResponse)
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


#: Reports what server-side playback did, so ``play_locally`` can be honest about
#: an outcome without changing the response BODY (#17779). Values: ``not-requested``,
#: ``played``, ``failed``, ``unavailable``.
SERVER_PLAYBACK_HEADER = "X-Server-Playback"


async def _play_on_server(request: Request, text: str, audio: bytes) -> str:
    """Play *audio*, the speech client's rendering of *text*, on the server's speakers. Returns the header value.

    ``voice_interface`` falls back to the offline engine when the audio cannot be played, and to nothing
    else: no playback path sends the text off this host (#23678). Absence and failure are both *reported*,
    not raised: the caller still receives the synthesized audio and can play it itself. Raising here would
    put a boot accident back in charge of the response, which is the whole defect (#17779).
    """
    voice_interface = getattr(request.app.state, "voice_interface", None)
    if voice_interface is None:
        logger.warning("#17779: play_locally requested but no local voice interface is loaded")
        return "unavailable"
    result = await voice_interface.speak_text(text, audio)
    if result.get("status") == "success":
        return "played"
    logger.warning("#17779: server-side playback failed: %s", result.get("message"))
    return "failed"


@router.post("/speak", response_model=None)  # Returns audio/wav Response — no Pydantic schema (#17779)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_speak_api",
    error_code_prefix="VOICE",
)
async def voice_speak_api(
    request: Request,
    text: str = Form(...),
    voice_id: str = Form(""),
    language: str = Form(""),
    current_user: dict = Depends(get_current_user),
    stream: bool = Form(False),
    play_locally: bool = Form(False),
):
    """Synthesize *text* and return it as ``audio/wav``.

    **One implementation, one shape** (#17779). This route used to choose between
    returning WAV bytes and returning ``{"message": ...}`` with no audio at all,
    depending on whether an optional pyttsx3 import had succeeded at boot -- so a
    client could not know which it would get, and on the JSON branch the audio
    played on the *server's* speakers instead of being returned.

    Synthesis is now unconditional. ``play_locally=true`` additionally speaks on
    the server, reported through the ``X-Server-Playback`` header rather than by
    changing the body, and it cannot be combined with ``stream`` -- see below.

    ``stream=true`` returns length-prefixed WAV chunks as they are synthesized
    (#13215); omitting it keeps the whole-utterance ``audio/wav`` contract.
    """
    security_layer = request.app.state.security_layer
    user_role = role_value(current_user.get("role"))
    if not security_layer.check_permission(user_role, "allow_voice_speak"):
        security_layer.audit_log(
            "voice_speak",
            user_role,
            "denied",
            {"text_preview": text[:50], "reason": "permission_denied"},
        )
        return JSONResponse(
            status_code=403,
            content={"message": "Permission denied to speak via voice."},
        )

    # Streaming sends bytes to the CALLER as they are produced; server playback
    # blocks until the whole utterance has been spoken here. Serving both from one
    # request would make `stream` silently useless, so the combination is refused
    # rather than quietly degraded. An error body is JSON as every error is; the
    # SUCCESS shape is audio/wav either way, which is the contract #17779 fixes.
    if play_locally and stream:
        return JSONResponse(
            status_code=400,
            content={"message": "play_locally cannot be combined with stream; request them separately."},
        )

    # Canonical TTS is the pocket-tts worker, always available and the only
    # synthesizer this route uses. Audit after synthesis — see voice_synthesize_api.
    response = await _synthesized_audio_response(request, text, voice_id, language, stream)
    playback = await _play_on_server(request, text, response.body) if play_locally else "not-requested"
    response.headers[SERVER_PLAYBACK_HEADER] = playback
    security_layer.audit_log(
        "voice_speak",
        user_role,
        "accepted" if stream else "success",
        {"via": "tts_worker", "server_playback": playback, "text_preview": text[:50]},
    )
    return response


@router.post("/synthesize", response_model=None)  # Returns audio/wav Response — no Pydantic schema
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_synthesize_api",
    error_code_prefix="VOICE",
)
async def voice_synthesize_api(
    request: Request,
    text: str = Form(...),
    voice_id: str = Form(""),
    language: str = Form(""),
    current_user: dict = Depends(get_current_user),
    stream: bool = Form(False),
):
    """Synthesize speech via the Pocket TTS worker.

    Returns a whole ``audio/wav`` body by default. With ``stream=true`` the
    response is ``application/octet-stream`` carrying
    ``[4-byte length][WAV]`` chunks emitted as the worker produces them, so
    the caller hears audio after the first ~250ms instead of after the whole
    utterance (#13215).
    """
    security_layer = request.app.state.security_layer
    user_role = role_value(current_user.get("role"))
    if not security_layer.check_permission(user_role, "allow_voice_speak"):
        security_layer.audit_log("voice_synthesize", user_role, "denied", {"reason": "permission_denied"})
        return JSONResponse(
            status_code=403,
            content={"message": "Permission denied to synthesize voice."},
        )

    # Synthesise first, then audit. Logging "success" before the worker is
    # called would record a success for a run that then 500s (#13215 review).
    # With stream=true the status is committed before the body is produced, so
    # the outcome is only ever "accepted" — a mid-stream worker failure cannot
    # be retracted once StreamingResponse has started.
    response = await _synthesized_audio_response(request, text, voice_id, language, stream)
    outcome = "accepted" if stream else "success"
    security_layer.audit_log("voice_synthesize", user_role, outcome, {"text_preview": text[:50]})
    return response


@router.post(  # Returns audio/wav Response — no Pydantic schema
    "/clone-voice",
    response_model=None,
    responses={400: {"description": "No consent attestation (voice.consent_required)"}},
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
    ref_bytes, consent = await attested_reference(reference_audio, current_user, consent_self, consent_speaker)
    try:
        with speech_failures():
            content = mark_wav_synthetic(await resolve_tts_provider().clone_voice(text, ref_bytes))
    except TTSReferenceAudioRejected as exc:
        raise reference_rejected(exc) from exc
    security_layer.audit_log("voice_clone", user_role, "success", {"text_preview": text[:50], "consent": consent})
    return Response(
        content=content,
        media_type="audio/wav",
        headers=mark_synthetic({"Content-Disposition": "attachment; filename=cloned_speech.wav"}),
    )


# ------------------------------------------------------------------
# Voice profile management (#1054)
# ------------------------------------------------------------------


@router.get("/voices", response_model=List[Dict[str, Any]])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_list_api",
    error_code_prefix="VOICE",
)
@service_opt_in("slm-voice-proxy")
async def voice_list_api():
    """List available voice profiles from TTS worker."""
    with speech_failures():
        return await resolve_tts_provider().list_voices()


@router.post(
    "/voices/create",
    response_model=VoiceCreateResponse,
    responses={400: {"description": "No consent attestation (voice.consent_required)"}},
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_create_api",
    error_code_prefix="VOICE",
)
async def voice_create_api(
    name: str = Form(...),
    audio: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    consent_self: bool = Form(False),
    consent_speaker: str = Form(""),
):
    """Create a voice profile from reference audio; the speaker's consent is attested and stored with it (#23316)."""
    audio_bytes, consent = await attested_reference(audio, current_user, consent_self, consent_speaker)
    try:
        with speech_failures():
            return await resolve_tts_provider().create_voice(name, audio_bytes, "ref.wav", consent=consent)
    except TTSReferenceAudioRejected as exc:
        raise reference_rejected(exc) from exc


@router.delete(
    "/voices/{voice_id}",
    response_model=VoiceDeleteResponse,
    responses={404: {"description": "No such voice"}, 409: {"description": "In use by a synthesis (voice.in_use)"}},
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_delete_api",
    error_code_prefix="VOICE",
)
async def voice_delete_api(voice_id: str):
    """Delete a custom voice profile."""
    tts = resolve_tts_provider()
    try:
        success = await tts.delete_voice(voice_id)
    except TTSVoiceInUse:  # #23315: a running synthesis holds it; the client may retry, it is not missing
        raise HTTPException(
            status_code=409, detail={"code": VOICE_IN_USE_CODE, "message": "The voice is in use by a synthesis"}
        ) from None
    if not success:
        return JSONResponse(status_code=404, content={"error": "Voice not found"})
    return {"deleted": voice_id}


# ------------------------------------------------------------------
# Audio transcription via Whisper (#1030)
# ------------------------------------------------------------------

from voice_processing.hallucination_filter import is_silence_hallucination  # noqa: E402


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
        text,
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


@router.post("/transcribe", response_model=VoiceTranscribeResponse, responses=QUEUED_RESPONSES)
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

    if queued := await queued_if_long(request, current_user, audio_bytes, audio.filename, language):
        return queued
    try:
        result = await by_choice.clip_result(audio_bytes, language, language_hint)  # None: this server is chosen
        result = result or await _transcribe_with_whisper(audio_bytes, judged_mime(audio), language, language_hint)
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
