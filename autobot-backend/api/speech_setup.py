# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How speech is recognised and spoken: read it, and choose.

Recognition: not configured, this server, or one external provider (#24187). Speech output: not configured or this
server (#23066).

The SLM's speech page reads through its voice proxy with the service key, which the read route admits by name,
and saves with a single-use permission the SLM gives for that one change (``security/slm_action_gate.py``). The
recognition choice is the one stored value the backend and the Celery worker already read
(``voice_processing/providers/selection.py``), the speech-output choice the one in
``voice_processing/synthesis/selection.py``; nothing is kept anywhere else, and no key is ever returned.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_speech_setup import SpeechChoice, SpeechSetup, SpeechSetupStatus
from api.speech_models import router as speech_models_router  # #24022
from auth_middleware import check_admin_permission, get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth import slm_action
from autobot_shared.error_boundaries import ErrorCategory, PassThroughError, with_error_handling
from media.audio import model_gate
from media.audio.speech_models import local_models_supported
from middleware.audit_middleware import audit_log_from_request
from security.slm_action_gate import speech_change_gate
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
        output_providers=await asyncio.to_thread(synthesis_selection.list_synthesis_providers),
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
