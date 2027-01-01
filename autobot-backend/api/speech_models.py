# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The optional speech models: list them, and download, stop or remove one (#24022).

Every signed-in user reads the list. Download, stop and remove are accepted only from the SLM's speech page of a
signed-in administrator, with a single-use permission for that one change (#24187, ``security/slm_action_gate.py``).
No agent tool calls these routes.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_speech_models import SpeechModelList, SpeechModelOut, SpeechModelRequest
from auth_middleware import get_current_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth import slm_action
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.ssot_hf_models import language_codes
from media.audio import model_download_job as job
from media.audio import speech_models
from middleware.audit_middleware import audit_log_from_request
from security.slm_action_gate import speech_change_gate
from services.audit.audit import ComplianceEventType, emit_compliance

router = APIRouter(prefix="/speech-models", tags=["voice", "speech-models"])

_SLM = "slm-voice-proxy"

#: HTTP status for each reason a request is refused.
_REFUSALS = {
    "busy": 409,
    "in_use": 409,
    "installed": 409,
    "not_running": 409,
    "disk_full": 507,
    "not_writable": 507,
    "unavailable": 503,
}


def _model_or_404(model_id: str) -> speech_models.SpeechModel:
    if (model := speech_models.find_speech_model(model_id)) is None:
        raise HTTPException(status_code=404, detail="unknown_model")
    return model


def _refused(exc: job.Refused) -> HTTPException:
    return HTTPException(status_code=_REFUSALS.get(exc.code, 409), detail=exc.code)


async def _out(model: speech_models.SpeechModel) -> SpeechModelOut:
    try:
        state = await job.status(model)
    except job.Refused as exc:
        raise _refused(exc) from exc
    return SpeechModelOut(
        model_id=model.model_id,
        language=model.language,
        language_codes=language_codes(model.language),
        license=model.license,
        size_bytes=model.size_bytes,
        **state,
    )


@router.get("", response_model=SpeechModelList)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="list_speech_models", error_code_prefix="SPEECH_MODELS"
)
@service_opt_in(_SLM)
async def list_speech_models(_user: dict = Depends(get_current_user)) -> SpeechModelList:
    """Each optional speech model and whether it is installed; empty where local models cannot run."""
    models = speech_models.optional_speech_models()
    return SpeechModelList(
        supported=speech_models.local_models_supported(),
        cache_writable=bool(models) and await asyncio.to_thread(speech_models.cache_writable),
        free_bytes=await asyncio.to_thread(speech_models.free_bytes) if models else 0,
        models=[await _out(model) for model in models],
    )


async def _act(request: Request, user: dict, action: str, model_id: str, work) -> None:
    """Run one person's change to a model's files, and put it in the audit log whatever came of it."""
    result = "error"
    try:
        await work()
        result = "success"
    except job.Refused as exc:
        result = "denied"
        raise _refused(exc) from exc
    finally:
        await audit_log_from_request(request, operation=f"speech_model.{action}", result=result, resource=model_id)
        emit_compliance(
            ComplianceEventType.CONFIG_CHANGED,
            str(user.get("user_id") or user.get("username") or "unknown"),
            resource_type="speech_model",
            resource_id=model_id,
            metadata={"action": action, "result": result},
        )


@router.post("/download", response_model=SpeechModelOut)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="download_speech_model", error_code_prefix="SPEECH_MODELS"
)
async def download_speech_model(
    body: SpeechModelRequest,
    request: Request,
    current_user: dict = Depends(speech_change_gate(slm_action.SPEECH_MODEL_DOWNLOAD)),
) -> SpeechModelOut:
    """Start, or continue, downloading a model."""
    model = _model_or_404(body.model_id)
    await _act(request, current_user, "download", model.model_id, lambda: job.start_download(model))
    return await _out(model)


@router.post("/stop", response_model=SpeechModelOut)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="stop_speech_model_download", error_code_prefix="SPEECH_MODELS"
)
async def stop_speech_model_download(
    body: SpeechModelRequest,
    request: Request,
    current_user: dict = Depends(speech_change_gate(slm_action.SPEECH_MODEL_STOP)),
) -> SpeechModelOut:
    """Stop a running download; what arrived is kept."""
    model = _model_or_404(body.model_id)
    await _act(request, current_user, "stop", model.model_id, lambda: job.request_stop(model.model_id))
    return await _out(model)


@router.post("/remove", response_model=SpeechModelOut)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="remove_speech_model", error_code_prefix="SPEECH_MODELS"
)
async def remove_speech_model(
    body: SpeechModelRequest,
    request: Request,
    current_user: dict = Depends(speech_change_gate(slm_action.SPEECH_MODEL_REMOVE)),
) -> SpeechModelOut:
    """Delete a model's files; refused while it is downloading or in use. Only a person asks for this."""
    model = _model_or_404(body.model_id)
    await _act(request, current_user, "remove", model.model_id, lambda: job.remove_model(model))
    return await _out(model)
