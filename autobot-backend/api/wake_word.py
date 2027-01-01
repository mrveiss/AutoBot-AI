# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Wake Word Detection API Endpoints
Issue #54 - Advanced Wake Word Detection Optimization

Authorization (#15745): every route here requires admin except
``POST /check``, which is unauthenticated by design -- the local voice
client calls it before any user session exists. Recorded on #15745 as a
decision rather than left as an ungated route nobody chose. That ruling
predates #16247, which records what an anonymous ``/check`` can do to the
shared detector -- see it before relying on this exception.

The SLM's speech page (#20976) reads the words and configuration with the
service key, which those two routes admit by name, and changes them with a
single-use permission (``security/slm_action_gate.py``).
"""

from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_system import (
    AddWakeWordRequest,
    WakeWordConfigRequest,
    WakeWordConfigUpdateResponse,
    WakeWordFeedbackResponse,
    WakeWordGetConfigResponse,
    WakeWordGetWordsResponse,
    WakeWordListeningStatusResponse,
    WakeWordListeningToggleResponse,
    WakeWordMutateResponse,
    WakeWordReportFeedbackRequest,
    WakeWordStatsResetResponse,
    WakeWordStatsResponse,
    WakeWordToggleResponse,
)
from api.schemas_wake_word import WakeWordCheckRequest, WakeWordCheckResponse
from auth_middleware import check_admin_permission, resolve_human_user
from auth_service_opt_in import service_opt_in
from autobot_shared.auth import slm_action
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from security.slm_action_gate import slm_or_admin_change_gate
from services.wake_word_matching import (
    WakeWordNotFound,
    WakeWordRefused,
    add_word,
    checked_wake_words,
    command_after,
    remove_word,
)
from services.wake_word_service import WakeWordConfig, WakeWordDetector, WakeWordEvent, get_wake_word_detector
from services.wake_word_store import WakeWordStoreUnavailable, wake_word_store
from type_defs.common import Metadata

logger = get_logger(__name__)
router = APIRouter(tags=["wake_word", "voice"])

_SLM = "slm-voice-proxy"
_MAY_ADD = slm_or_admin_change_gate(lambda _request: slm_action.WAKE_WORD_ADD)
_MAY_REMOVE = slm_or_admin_change_gate(lambda request: slm_action.wake_word_removal(request.path_params["wake_word"]))
_MAY_CONFIGURE = slm_or_admin_change_gate(lambda _request: slm_action.WAKE_WORD_CONFIG)
_MAY_ENABLE = slm_or_admin_change_gate(lambda _request: slm_action.WAKE_WORD_ENABLE)
_MAY_DISABLE = slm_or_admin_change_gate(lambda _request: slm_action.WAKE_WORD_DISABLE)

# What a caller is told. The exception itself goes to the log, never into the answer.
_UNREADABLE = "The wake word settings could not be read."
_UNAVAILABLE = "The wake word settings could not be read or saved."
_NOT_FOUND = "This wake word is not configured."
_REFUSED = "This change is not allowed: a wake word is too short or too long, or none would remain."


async def _saved_detector() -> WakeWordDetector:
    """This worker's detector with the saved settings applied; 503 when they cannot be read (#20976)."""
    try:
        return await wake_word_store().refresh(get_wake_word_detector())
    except WakeWordStoreUnavailable as exc:
        logger.warning("Wake word settings are not available: %s", exc)
        raise HTTPException(status_code=503, detail=_UNREADABLE) from exc


async def _save_settings(change: Callable[[WakeWordConfig], Any]) -> tuple[WakeWordDetector, Any]:
    """Save one change for every worker: 400 or 404 when it is refused, 503 when it cannot be saved."""
    detector = get_wake_word_detector()
    try:
        result = await wake_word_store().update(detector, change)
    except WakeWordNotFound as exc:
        logger.info("Wake word change refused: %s", exc)
        raise HTTPException(status_code=404, detail=_NOT_FOUND) from exc
    except WakeWordRefused as exc:
        logger.info("Wake word change refused: %s", exc)
        raise HTTPException(status_code=400, detail=_REFUSED) from exc
    except WakeWordStoreUnavailable as exc:
        logger.warning("Wake word settings are not available: %s", exc)
        raise HTTPException(status_code=503, detail=_UNAVAILABLE) from exc
    return detector, result


async def _signed_in(request: Request) -> bool:
    """Whether a signed-in person is asking. A sign-in that is refused counts as none: anyone may call /check."""
    try:
        return await resolve_human_user(request) is not None
    except HTTPException as exc:
        logger.debug("Wake word check answered as anonymous: %s", exc.status_code)
        return False


@router.post("/check", response_model=WakeWordCheckResponse, response_model_exclude_none=True)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="check_wake_word",
    error_code_prefix="WAKE_WORD",
)
async def check_wake_word(request: WakeWordCheckRequest, http_request: Request) -> WakeWordCheckResponse:
    """
    Check if text contains a wake word.

    This endpoint analyzes the provided text to detect wake words with
    confidence scoring and false positive reduction. Nothing of the text is kept or logged.
    """
    signed_in = await _signed_in(http_request)
    detector = await _saved_detector()
    # Evaluate only: /check must never change the shared detector's cooldown,
    # history or stats, since anyone may call it (#16247).
    event = detector.match_text(request.text, request.confidence)
    return _verdict(detector.config, request.text, event, signed_in)


def _verdict(config: WakeWordConfig, text: str, event: WakeWordEvent | None, signed_in: bool) -> WakeWordCheckResponse:
    """What the caller is told of *event*.

    Only the verdict and the confidence (owner ruling on #16247). The matched wake word and the threshold stay
    server-side: anyone may call /check, and returning them would let a caller probe the configured word and tune
    input against the exact threshold. A signed-in person, who is shown the words anyway, is also told whether a
    wake word begins a sentence and what follows it: where the phrase ends is decided here only (#20976).
    """
    confidence = event.confidence if event else 0.0
    if not signed_in:
        return WakeWordCheckResponse(detected=event is not None, confidence=confidence)
    found = command_after(text, config.wake_words) if event else None
    command, first_sentence = found or (None, None)
    return WakeWordCheckResponse(
        detected=event is not None,
        confidence=confidence,
        enabled=config.enabled,
        addressed=found is not None,
        command=command,
        first_sentence=first_sentence,
    )


@router.get("/words", response_model=WakeWordGetWordsResponse, dependencies=[Depends(check_admin_permission)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_wake_words",
    error_code_prefix="WAKE_WORD",
)
@service_opt_in(_SLM)
async def get_wake_words() -> Metadata:
    """Get list of configured wake words"""
    detector = await _saved_detector()
    return {
        "wake_words": detector.get_wake_words(),
        "total": len(detector.get_wake_words()),
    }


@router.post("/words", response_model=WakeWordMutateResponse, dependencies=[Depends(_MAY_ADD)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="add_wake_word",
    error_code_prefix="WAKE_WORD",
)
async def add_wake_word(request: AddWakeWordRequest) -> Metadata:
    """Add a new wake word to the detection list"""
    detector, success = await _save_settings(lambda config: add_word(config.wake_words, request.wake_word))

    if success:
        return {
            "success": True,
            "message": f"Wake word '{request.wake_word}' added successfully",
            "wake_words": detector.get_wake_words(),
        }

    return {
        "success": False,
        "message": f"Wake word '{request.wake_word}' already exists",
        "wake_words": detector.get_wake_words(),
    }


@router.delete("/words/{wake_word}", response_model=WakeWordMutateResponse, dependencies=[Depends(_MAY_REMOVE)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="remove_wake_word",
    error_code_prefix="WAKE_WORD",
)
async def remove_wake_word(wake_word: str) -> Metadata:
    """Remove a wake word from the detection list"""

    def _remove(config: WakeWordConfig) -> None:
        # Ensure at least one wake word remains
        if len(config.wake_words) <= 1:
            raise WakeWordRefused("Cannot remove the last wake word. At least one must remain.")
        if not remove_word(config.wake_words, wake_word):
            raise WakeWordNotFound(f"Wake word '{wake_word}' not found")

    detector, _ = await _save_settings(_remove)

    return {
        "success": True,
        "message": f"Wake word '{wake_word}' removed successfully",
        "wake_words": detector.get_wake_words(),
    }


@router.get("/config", response_model=WakeWordGetConfigResponse, dependencies=[Depends(check_admin_permission)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_wake_word_config",
    error_code_prefix="WAKE_WORD",
)
@service_opt_in(_SLM)
async def get_wake_word_config() -> Metadata:
    """Get current wake word detection configuration"""
    detector = await _saved_detector()
    return detector.get_config()


@router.put("/config", response_model=WakeWordConfigUpdateResponse, dependencies=[Depends(_MAY_CONFIGURE)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_wake_word_config",
    error_code_prefix="WAKE_WORD",
)
async def update_wake_word_config(request: WakeWordConfigRequest) -> Metadata:
    """Update wake word detection configuration"""
    updates = {}
    if request.enabled is not None:
        updates["enabled"] = request.enabled
    if request.wake_words is not None:
        updates["wake_words"] = request.wake_words
    if request.confidence_threshold is not None:
        updates["confidence_threshold"] = request.confidence_threshold
    if request.cooldown_seconds is not None:
        updates["cooldown_seconds"] = request.cooldown_seconds
    if request.adaptive_threshold is not None:
        updates["adaptive_threshold"] = request.adaptive_threshold
    if request.max_false_positive_rate is not None:
        updates["max_false_positive_rate"] = request.max_false_positive_rate
    if request.max_cpu_percent is not None:
        updates["max_cpu_percent"] = request.max_cpu_percent

    def _update(config: WakeWordConfig) -> None:
        for name, value in updates.items():
            # The word list passes the same checks as POST and DELETE /words.
            setattr(config, name, checked_wake_words(value) if name == "wake_words" else value)

    detector = (await _save_settings(_update))[0] if updates else await _saved_detector()

    return {
        "success": True,
        "message": "Configuration updated",
        "config": detector.get_config(),
    }


@router.get("/stats", response_model=WakeWordStatsResponse, dependencies=[Depends(check_admin_permission)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_wake_word_stats",
    error_code_prefix="WAKE_WORD",
)
async def get_wake_word_stats() -> Metadata:
    """Get wake word detection statistics"""
    detector = await _saved_detector()
    return detector.get_stats()


@router.post("/stats/reset", response_model=WakeWordStatsResetResponse, dependencies=[Depends(check_admin_permission)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="reset_wake_word_stats",
    error_code_prefix="WAKE_WORD",
)
async def reset_wake_word_stats() -> Metadata:
    """Reset wake word detection statistics"""
    detector = await _saved_detector()
    detector.reset_stats()
    return {
        "success": True,
        "message": "Statistics reset successfully",
        "stats": detector.get_stats(),
    }


@router.post("/feedback", response_model=WakeWordFeedbackResponse, dependencies=[Depends(check_admin_permission)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="report_detection_feedback",
    error_code_prefix="WAKE_WORD",
)
async def report_detection_feedback(request: WakeWordReportFeedbackRequest) -> Metadata:
    """
    Report feedback on the last wake word detection.

    This helps the adaptive threshold system improve accuracy over time.
    """
    detector = await _saved_detector()

    if request.is_correct:
        detector.report_true_positive()
        message = "True positive reported - threshold may be adjusted for better convenience"
    else:
        detector.report_false_positive()
        message = "False positive reported - threshold increased to reduce false alarms"

    return {"success": True, "message": message, "stats": detector.get_stats()}


@router.post("/enable", response_model=WakeWordToggleResponse, dependencies=[Depends(_MAY_ENABLE)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="enable_wake_word",
    error_code_prefix="WAKE_WORD",
)
async def enable_wake_word() -> Metadata:
    """Enable wake word detection"""
    detector, _ = await _save_settings(lambda config: setattr(config, "enabled", True))
    detector.enable()
    return {
        "success": True,
        "message": "Wake word detection enabled",
        "config": detector.get_config(),
    }


@router.post("/disable", response_model=WakeWordToggleResponse, dependencies=[Depends(_MAY_DISABLE)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="disable_wake_word",
    error_code_prefix="WAKE_WORD",
)
async def disable_wake_word() -> Metadata:
    """Disable wake word detection"""
    detector, _ = await _save_settings(lambda config: setattr(config, "enabled", False))
    detector.disable()
    return {
        "success": True,
        "message": "Wake word detection disabled",
        "config": detector.get_config(),
    }


# -------------------------------------------------------------------------
# Background listening loop endpoints (issue #927: CPU optimization)
# -------------------------------------------------------------------------


@router.post(
    "/listening/start", response_model=WakeWordListeningToggleResponse, dependencies=[Depends(check_admin_permission)]
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="start_listening",
    error_code_prefix="WAKE_WORD",
)
async def start_listening() -> Metadata:
    """
    Start the always-on background listening loop.

    The loop runs with CPU-aware duty cycling: it automatically throttles
    polling frequency when CPU usage approaches max_cpu_percent.
    """
    detector = await _saved_detector()
    await detector.start_listening()
    return {
        "success": True,
        "message": "Background listening started",
        "status": detector.get_listening_status(),
    }


@router.post(
    "/listening/stop", response_model=WakeWordListeningToggleResponse, dependencies=[Depends(check_admin_permission)]
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="stop_listening",
    error_code_prefix="WAKE_WORD",
)
async def stop_listening() -> Metadata:
    """Stop the always-on background listening loop."""
    detector: WakeWordDetector = get_wake_word_detector()
    await detector.stop_listening()
    return {
        "success": True,
        "message": "Background listening stopped",
        "status": detector.get_listening_status(),
    }


@router.get(
    "/listening/status", response_model=WakeWordListeningStatusResponse, dependencies=[Depends(check_admin_permission)]
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_listening_status",
    error_code_prefix="WAKE_WORD",
)
async def get_listening_status() -> Metadata:
    """
    Get background listening status including real-time CPU metrics.

    Returns duty cycle, throttle event count, and current CPU usage
    to help operators tune max_cpu_percent for their hardware.
    """
    detector = await _saved_detector()
    return detector.get_listening_status()
