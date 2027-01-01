# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How speech is recognised: read it, and choose not configured, this server, or one external provider (#24187).

The SLM's speech page reads through its voice proxy with the service key, which the read route admits by name,
and saves with a single-use permission the SLM gives for that one change (``security/slm_action_gate.py``). The
choice is the one stored value the backend and the Celery worker already read
(``voice_processing/providers/selection.py``); nothing is kept anywhere else, and no key is ever returned.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_speech_setup import SpeechChoice, SpeechSetup, SpeechSetupStatus
from api.speech_models import router as speech_models_router  # #24022
from auth_middleware import check_admin_permission, get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth import slm_action
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.error_boundaries import ErrorCategory, PassThroughError, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, rearm_once
from media.audio import model_gate
from media.audio.speech_models import local_models_supported
from middleware.audit_middleware import audit_log_from_request
from security.slm_action_gate import speech_change_gate
from services.wake_word_service import get_wake_word_detector
from services.wake_word_store import WakeWordStoreUnavailable, wake_word_store
from voice_processing.providers import selection

router = APIRouter(prefix="/speech-setup", tags=["voice", "speech-setup"])
#: Mounted with ``router``, beside it: /voice/speech-models.
models_router = speech_models_router

_SLM = "slm-voice-proxy"
logger = get_logger(__name__)
#: The status is asked for by a page that is waiting: the words are left out rather than waited for.
_WORDS_WAIT_S = env_float_clamped("AUTOBOT_WAKE_WORD_STATUS_TIMEOUT_SECONDS", 1.0, min_v=0.1, max_v=10.0)
_SLOW = "wake_words_slow"


async def _setup() -> SpeechSetup:
    providers = await asyncio.to_thread(selection.list_available_providers)  # #23409: reads the vault
    return SpeechSetup(choice=await asyncio.to_thread(selection.recognition_choice), providers=providers)


async def _wake_words() -> list[str] | None:
    """The words a person can say (#20976): empty while switched off, None when the settings cannot be read."""
    try:
        detector = await asyncio.wait_for(wake_word_store().refresh(get_wake_word_detector()), _WORDS_WAIT_S)
    except WakeWordStoreUnavailable:
        return None  # the store has logged why
    except asyncio.TimeoutError:
        log_once(logger, logging.WARNING, _SLOW, "The wake words were not read in %s s", _WORDS_WAIT_S)
        return None
    rearm_once(logger.name, _SLOW)
    return detector.get_wake_words() if detector.config.enabled else []


@router.get("/status", response_model=SpeechSetupStatus)
@with_error_handling(category=ErrorCategory.SERVER_ERROR, operation="speech_setup_status", error_code_prefix="VOICE")
async def speech_setup_status(_user: dict = Depends(get_current_user), wake_words: bool = False) -> SpeechSetupStatus:
    """Whether recognition is configured and whether audio leaves AutoBot, for signed-in users.

    With *wake_words*, also the words a person can say (#20976): only the page that listens for them asks.
    """
    choice = await asyncio.to_thread(selection.recognition_choice)
    missing = choice == selection.LOCAL and local_models_supported()
    return SpeechSetupStatus(
        configured=choice is not None,
        external=choice not in (None, selection.LOCAL),
        local_model_missing=missing and not await asyncio.to_thread(model_gate.default_model_here),
        wake_words=await _wake_words() if wake_words else None,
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
