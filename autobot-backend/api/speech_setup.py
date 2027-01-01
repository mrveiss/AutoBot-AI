# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How speech is recognised and spoken: read it, and choose.

Recognition: not configured, this server, or one external provider (#24187). Speech output: the same (#23066).

The SLM's speech page reads through its voice proxy with the service key, which the read route admits by name,
and saves with a single-use permission the SLM gives for that one change (``security/slm_action_gate.py``). The
recognition choice is the one stored value the backend and the Celery worker already read
(``voice_processing/providers/selection.py``), the speech-output choice the one in
``voice_processing/synthesis/selection.py``; nothing is kept anywhere else, and no key is ever returned.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_speech_setup import (
    SpeechChoice,
    SpeechOutputServerSettings,
    SpeechServerSettings,
    SpeechSetup,
    SpeechSetupStatus,
)
from api.speech_models import router as speech_models_router  # #24022
from auth_middleware import check_admin_permission, get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth import slm_action
from autobot_shared.error_boundaries import ErrorCategory, PassThroughError, with_error_handling
from media.audio import model_gate
from media.audio.speech_models import local_models_supported
from middleware.audit_middleware import audit_log_from_request
from security.slm_action_gate import speech_change_gate
from voice_processing import speech_output_server, speech_server
from voice_processing.providers import selection
from voice_processing.synthesis import selection as synthesis_selection

router = APIRouter(prefix="/speech-setup", tags=["voice", "speech-setup"])
#: Mounted with ``router``, beside it: /voice/speech-models.
models_router = speech_models_router

_SLM = "slm-voice-proxy"


async def _setup() -> SpeechSetup:
    providers = await asyncio.to_thread(selection.list_available_providers)  # #23409: reads the vault
    return SpeechSetup(
        choice=await asyncio.to_thread(selection.recognition_choice),
        providers=providers,
        output_choice=await asyncio.to_thread(synthesis_selection.speech_output_choice),
        output_providers=await synthesis_selection.list_synthesis_providers(),
    )


@router.get("/status", response_model=SpeechSetupStatus)
@with_error_handling(category=ErrorCategory.SERVER_ERROR, operation="speech_setup_status", error_code_prefix="VOICE")
async def speech_setup_status(_user: dict = Depends(get_current_user)) -> SpeechSetupStatus:
    """Whether recognition is configured, and whether audio leaves AutoBot; for every signed-in user."""
    choice = await asyncio.to_thread(selection.recognition_choice)
    missing = choice == selection.LOCAL and local_models_supported()
    return SpeechSetupStatus(
        configured=choice is not None,
        external=choice not in (None, selection.LOCAL),
        server=choice == speech_server.SPEECH_SERVER_ID,
        local_model_missing=missing and not await asyncio.to_thread(model_gate.default_model_here),
    )


@router.get("", response_model=SpeechSetup, dependencies=[Depends(check_admin_permission)])
@with_error_handling(category=ErrorCategory.SERVER_ERROR, operation="speech_setup_read", error_code_prefix="VOICE")
@service_opt_in(_SLM)
async def read_speech_setup() -> SpeechSetup:
    """The choice and, per external provider, whether its key is stored."""
    return await _setup()


@router.put("/choice", response_model=SpeechSetup, dependencies=[Depends(speech_change_gate(slm_action.SPEECH_CHOOSE))])
@with_error_handling(category=ErrorCategory.SERVER_ERROR, operation="speech_setup_choose", error_code_prefix="VOICE")
async def choose_speech_recognition(body: SpeechChoice, request: Request) -> SpeechSetup:
    """Save the choice; it holds for every backend worker at once."""
    try:
        await asyncio.to_thread(selection.set_recognition_choice, body.choice)
    except PassThroughError:
        raise  # a refused settings write is a ValueError too, and not a bad choice (#23738)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="unknown_provider") from exc
    await audit_log_from_request(request, operation="speech_recognition.choose", resource=body.choice or "unset")
    return await _setup()


@router.put(
    "/output-choice",
    response_model=SpeechSetup,
    dependencies=[Depends(speech_change_gate(slm_action.SPEECH_OUTPUT_CHOOSE))],
)
@with_error_handling(category=ErrorCategory.SERVER_ERROR, operation="speech_output_choose", error_code_prefix="VOICE")
async def choose_speech_output(body: SpeechChoice, request: Request) -> SpeechSetup:
    """Save who speaks; it holds for every backend worker at once (#23066)."""
    try:
        await asyncio.to_thread(synthesis_selection.set_speech_output_choice, body.choice)
    except PassThroughError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="unknown_provider") from exc
    await audit_log_from_request(request, operation="speech_output.choose", resource=body.choice or "unset")
    return await _setup()


@router.get(
    "/server",
    response_model=SpeechServerSettings,
    dependencies=[Depends(speech_change_gate(slm_action.SPEECH_SERVER_READ))],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="speech_setup_server_read", error_code_prefix="VOICE"
)
async def read_speech_server() -> SpeechServerSettings:
    """The speech server's address and model id, only for who may change them: the SLM's permission (#23314)."""
    saved = await asyncio.to_thread(speech_server.read_server)
    return SpeechServerSettings(**saved._asdict()) if saved else SpeechServerSettings(base_url="", model_id="")


async def _save_server(request: Request, server, save, operation: str) -> SpeechSetup:
    """Save either speech server: ``http`` beyond private networks is refused; the address is audited."""
    if server and await speech_server.needs_https(server.base_url):
        raise HTTPException(status_code=422, detail="speech_server_needs_https")
    await asyncio.to_thread(save, server)
    await audit_log_from_request(request, operation=operation, resource=server.base_url if server else "unset")
    return await _setup()


@router.put("/server", response_model=SpeechSetup, dependencies=[Depends(speech_change_gate(slm_action.SPEECH_SERVER))])
@with_error_handling(category=ErrorCategory.SERVER_ERROR, operation="speech_setup_server", error_code_prefix="VOICE")
async def save_speech_server(body: SpeechServerSettings, request: Request) -> SpeechSetup:
    """Save the speech server's address and model id; it does not choose the server (#23314)."""
    try:
        server = speech_server.clean_server(body.base_url, body.model_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="invalid_speech_server") from exc
    return await _save_server(request, server, speech_server.save_server, "speech_recognition.server")


@router.get(
    "/output-server",
    response_model=SpeechOutputServerSettings,
    dependencies=[Depends(speech_change_gate(slm_action.SPEECH_OUTPUT_SERVER_READ))],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="speech_output_server_read", error_code_prefix="VOICE"
)
async def read_speech_output_server() -> SpeechOutputServerSettings:
    """The speaking server as saved, only for who may change it: the SLM's permission (#23066)."""
    saved = await asyncio.to_thread(speech_output_server.read_output_server)
    if saved is None:
        return SpeechOutputServerSettings(base_url="", model_id="", voices=[], default_voice="", languages=[])
    return SpeechOutputServerSettings(**saved._asdict())


@router.put(
    "/output-server",
    response_model=SpeechSetup,
    dependencies=[Depends(speech_change_gate(slm_action.SPEECH_OUTPUT_SERVER))],
)
@with_error_handling(category=ErrorCategory.SERVER_ERROR, operation="speech_output_server", error_code_prefix="VOICE")
async def save_speech_output_server(body: SpeechOutputServerSettings, request: Request) -> SpeechSetup:
    """Save the speaking server; it does not choose it (#23066)."""
    try:
        server = speech_output_server.clean_output_server(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="invalid_speech_server") from exc
    return await _save_server(request, server, speech_output_server.save_output_server, "speech_output.server")
