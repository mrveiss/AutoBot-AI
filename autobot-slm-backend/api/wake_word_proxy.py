# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The wake word calls of the SLM's speech page (#20976).

The words, the configuration and the on/off switch live on the main backend; nothing is stored here. Read and
change go the way the speech setup's do (``api/voice_proxy.py``): the service key, and for a change a single-use
permission for exactly that request, given to a usable administrator account only. The paths are the backend's.
"""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from autobot_shared.auth import slm_action
from autobot_shared.logging_manager import get_logger
from services.auth import get_current_user
from services.main_backend_client import forward_to_main_backend
from services.speech_action_permission import permission_headers

logger = get_logger(__name__)

router = APIRouter(prefix="/wake_word", tags=["wake-word-proxy"])

_SERVICE = "Wake word"
User = Annotated[dict, Depends(get_current_user)]


def _body_schema(properties: dict) -> dict:
    """The body is passed on as it is; declared so that the generated client types carry it."""
    schema = {"type": "object", "properties": properties}
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


async def _send_wake_word_change(
    request: Request, current_user: dict, action: str, api_path: str, what: str
) -> Response:
    permission = await permission_headers(request, current_user, action)
    logger.info("%s by %s", what, current_user.get("sub"))
    return await forward_to_main_backend(request, api_path, _SERVICE, extra_headers=permission)


@router.get("/words")
async def proxy_wake_words(request: Request, current_user: User) -> Response:
    """The words configured for the installation."""
    return await forward_to_main_backend(request, "wake_word/words", _SERVICE)


@router.get("/config")
async def proxy_wake_word_config(request: Request, current_user: User) -> Response:
    """Whether the wake word is on, and its settings."""
    return await forward_to_main_backend(request, "wake_word/config", _SERVICE)


@router.post("/words", openapi_extra=_body_schema({"wake_word": {"type": "string"}}))
async def proxy_wake_word_add(request: Request, current_user: User) -> Response:
    """Add a wake word (admin)."""
    return await _send_wake_word_change(
        request, current_user, slm_action.WAKE_WORD_ADD, "wake_word/words", "Wake word added"
    )


@router.delete("/words/{wake_word}")
async def proxy_wake_word_remove(wake_word: str, request: Request, current_user: User) -> Response:
    """Remove a wake word (admin)."""
    return await _send_wake_word_change(
        request,
        current_user,
        slm_action.wake_word_removal(wake_word),
        f"wake_word/words/{quote(wake_word, safe='')}",
        "Wake word removal asked for",
    )


@router.put(
    "/config",
    openapi_extra=_body_schema({"confidence_threshold": {"type": "number"}, "cooldown_seconds": {"type": "number"}}),
)
async def proxy_wake_word_settings(request: Request, current_user: User) -> Response:
    """Change the threshold and the cooldown (admin)."""
    return await _send_wake_word_change(
        request, current_user, slm_action.WAKE_WORD_CONFIG, "wake_word/config", "Wake word settings changed"
    )


@router.post("/enable")
async def proxy_wake_word_on(request: Request, current_user: User) -> Response:
    """Switch the wake word on for the installation (admin)."""
    return await _send_wake_word_change(
        request, current_user, slm_action.WAKE_WORD_ENABLE, "wake_word/enable", "Wake word switched on"
    )


@router.post("/disable")
async def proxy_wake_word_off(request: Request, current_user: User) -> Response:
    """Switch the wake word off for the installation (admin)."""
    return await _send_wake_word_change(
        request, current_user, slm_action.WAKE_WORD_DISABLE, "wake_word/disable", "Wake word switched off"
    )
