# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The speech-output routes of ``/voice``: synthesis and the voices (#24405).

``api/voice.py`` includes this router, so paths, tags and the schema are those of the voice routes. What is spoken
goes through ``services/speech_output.py``; who may ask is ``api/voice_access.py``'s rule. The one-off clone stays
in ``api/voice.py``.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse

from api import voice_access
from api.schemas_agent import VoiceCreateResponse
from api.schemas_code import VoiceDeleteResponse
from api.schemas_voice import VoiceLimitsResponse
from api.voice_consent import attested_reference
from api.voice_failures import reference_rejected, speech_failures, with_first_chunk
from auth_middleware import check_admin_permission, get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth.permissions import role_value
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from services import speech_output
from services.synthetic_audio import mark_synthetic
from services.tts_client import VOICE_IN_USE_CODE, TTSReferenceAudioRejected, TTSVoiceInUse

router = APIRouter()  # no router-wide gate: each route states its own (#24385)
logger = get_logger(__name__)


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
    async with aclosing(speech_output.wav_chunks(text, voice_id=voice_id, language=language)) as stream:
        async for marked in stream:
            yield len(marked).to_bytes(4, "big") + marked


async def _synthesized_audio_response(req: Request, text: str, voice_id: str, language: str, stream: bool) -> Response:
    """Return synthesized speech, chunk-by-chunk when the caller opts in (#13215).

    Without ``stream`` the response is the whole-utterance ``audio/wav`` blob
    every existing caller expects, so time-to-first-byte equals total synthesis
    time. With it, bytes leave as soon as the worker produces them.
    """
    with speech_failures():
        if stream:
            return StreamingResponse(
                await with_first_chunk(_framed_audio_chunks(text, voice_id, language), req.is_disconnected),
                media_type=AUDIO_STREAM_MEDIA_TYPE,
                headers=mark_synthetic({AUDIO_STREAM_FRAMING_HEADER: AUDIO_STREAM_FRAMING}),
            )
        content = await speech_output.whole_wav(text, voice_id=voice_id, language=language)
    return Response(
        content=content,
        media_type="audio/wav",
        headers=mark_synthetic({"Content-Disposition": "attachment; filename=speech.wav"}),
    )


#: Reports what server-side playback did, so ``play_locally`` can be honest about
#: an outcome without changing the response BODY (#17779). Values: ``not-requested``,
#: ``played``, ``failed``, ``unavailable``.
SERVER_PLAYBACK_HEADER = "X-Server-Playback"


async def _play_on_server(request: Request, text: str, audio: bytes) -> str:
    """Play *audio*, the speech client's rendering of *text*, on the server's speakers. Returns the header value.

    ``voice_interface`` plays this audio and no other engine speaks in its place (#23066): no playback path
    sends the text off this host (#23678). Absence and failure are both *reported*,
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


@router.post(
    "/speak",
    response_model=None,
    responses={413: {"description": "The text is longer than one request may speak (voice.text_too_long)"}},
)  # Returns audio/wav Response — no Pydantic schema (#17779)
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

    voice_access.require_admin_for_playback(request, current_user, play_locally)
    await voice_access.require_offered_voice(request, current_user, voice_id, speech_output.resolve_tts_provider)
    with speech_failures():
        speech_output.admit(text)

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
    playback = "not-requested"
    if play_locally:  # the server speakers get the audio, and the text as it was prepared
        playback = await _play_on_server(request, speech_output.spoken_text(text, language), response.body)
    response.headers[SERVER_PLAYBACK_HEADER] = playback
    security_layer.audit_log(
        "voice_speak",
        user_role,
        "accepted" if stream else "success",
        {"via": "tts_worker", "server_playback": playback, "text_preview": text[:50]},
    )
    return response


@router.post(
    "/synthesize",
    response_model=None,
    responses={413: {"description": "The text is longer than one request may speak (voice.text_too_long)"}},
)  # Returns audio/wav Response — no Pydantic schema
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
    turn_language: str = Form(""),  # of a voice turn (#20113); one not spoken is a 422 (voice_failures)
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

    await voice_access.require_offered_voice(request, current_user, voice_id, speech_output.resolve_tts_provider)
    with speech_failures():
        speech_output.admit(text)
        if isinstance(turn_language, str):  # a direct caller that leaves it out hands over the Form default
            await asyncio.to_thread(speech_output.admit_turn_language, turn_language)
    # Synthesise first, then audit. Logging "success" before the worker is
    # called would record a success for a run that then 500s (#13215 review).
    # With stream=true the status is committed before the body is produced, so
    # the outcome is only ever "accepted" — a mid-stream worker failure cannot
    # be retracted once StreamingResponse has started.
    response = await _synthesized_audio_response(request, text, voice_id, language, stream)
    outcome = "accepted" if stream else "success"
    security_layer.audit_log("voice_synthesize", user_role, outcome, {"text_preview": text[:50]})
    return response


# ------------------------------------------------------------------
# What one request may ask for (#24405)
# ------------------------------------------------------------------


@router.get("/limits", response_model=VoiceLimitsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_limits_api",
    error_code_prefix="VOICE",
)
async def voice_limits_api(current_user: dict = Depends(voice_access.require_speaker)):
    """The longest text, in characters, that one request may have spoken; the page cuts its own to fit."""
    return {"max_text_chars": speech_output.MAX_TEXT_CHARS}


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
async def voice_list_api(current_user: dict = Depends(voice_access.require_voice_list)):
    """List the chosen speech provider's voices."""
    with speech_failures():
        tts = await asyncio.to_thread(speech_output.resolve_tts_provider)
        return await voice_access.voices_for(current_user, await tts.list_voices())


@router.post(
    "/voices/create",
    response_model=VoiceCreateResponse,
    dependencies=[Depends(check_admin_permission)],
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
            tts = await asyncio.to_thread(speech_output.resolve_tts_provider)
            return await tts.create_voice(name, audio_bytes, "ref.wav", consent=consent)
    except TTSReferenceAudioRejected as exc:
        raise reference_rejected(exc) from exc


@router.delete(
    "/voices/{voice_id}",
    response_model=VoiceDeleteResponse,
    dependencies=[Depends(check_admin_permission)],
    responses={404: {"description": "No such voice"}, 409: {"description": "In use by a synthesis (voice.in_use)"}},
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_delete_api",
    error_code_prefix="VOICE",
)
async def voice_delete_api(voice_id: str):
    """Delete a custom voice profile."""
    try:
        with speech_failures():
            tts = await asyncio.to_thread(speech_output.resolve_tts_provider)
            success = await tts.delete_voice(voice_id)
    except TTSVoiceInUse:  # #23315: a running synthesis holds it; the client may retry, it is not missing
        raise HTTPException(
            status_code=409, detail={"code": VOICE_IN_USE_CODE, "message": "The voice is in use by a synthesis"}
        ) from None
    if not success:
        return JSONResponse(status_code=404, content={"error": "Voice not found"})
    return {"deleted": voice_id}
