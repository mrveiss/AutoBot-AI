# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Voice API Proxy

Proxies voice-related requests to the main AutoBot backend.
The main backend's ``GET /voice/voices`` names this proxy as a service caller, admitted by
X-Internal-API-Key; its other voice routes judge the token the proxy forwards beside the key.

Related Issue: #1145
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response

from autobot_shared.auth import slm_action
from services.auth import get_current_user
from services.main_backend_client import forward_to_main_backend  # #20760: the one client
from services.speech_action_permission import permission_headers  # #24187

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/voice", tags=["voice-proxy"])


# Explicit single-method route for the call the SLM frontend makes, so it is in the OpenAPI schema
# with a unique operationId (#22613). It precedes the hidden catch-all below.
@router.get("/voices")
async def voice_list_voices(
    request: Request,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> Response:
    """List the voices available for personality voice assignment."""
    return await forward_to_main_backend(request, "voice/voices", "Voice")


# The calls of the SLM's speech page (#24187, #23066). The choices and the models live on the main backend;
# nothing about them is stored here. A change carries a single-use permission for exactly that request, given to a
# usable administrator account only, and names who made it in this log.
async def _send_change(request: Request, current_user: dict, action: str, api_path: str, what: str) -> Response:
    permission = await permission_headers(request, current_user, action)
    logger.info("%s by %s", what, current_user.get("sub"))
    return await forward_to_main_backend(request, api_path, "Voice", extra_headers=permission)


@router.get("/speech-setup")
async def speech_setup(request: Request, current_user: Annotated[dict, Depends(get_current_user)]) -> Response:
    """The speech choices, which providers have a key, and who can speak."""
    return await forward_to_main_backend(request, "voice/speech-setup", "Voice")


#: The body is passed on as it is; declared here so that the generated client types carry it.
_CHOICE_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": {"choice": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
                }
            }
        },
    }
}


@router.put("/speech-setup/choice", openapi_extra=_CHOICE_BODY)
async def speech_setup_choice(request: Request, current_user: Annotated[dict, Depends(get_current_user)]) -> Response:
    """Choose how speech is recognised (admin)."""
    return await _send_change(
        request,
        current_user,
        slm_action.SPEECH_CHOOSE,
        "voice/speech-setup/choice",
        "Speech recognition choice changed",
    )


@router.put("/speech-setup/output-choice", openapi_extra=_CHOICE_BODY)
async def speech_output_choice_change(
    request: Request, current_user: Annotated[dict, Depends(get_current_user)]
) -> Response:
    """Choose who speaks (admin)."""
    return await _send_change(
        request,
        current_user,
        slm_action.SPEECH_OUTPUT_CHOOSE,
        "voice/speech-setup/output-choice",
        "Speech output choice changed",
    )


_SERVER_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": {"base_url": {"type": "string"}, "model_id": {"type": "string"}},
                    "required": ["base_url", "model_id"],
                }
            }
        },
    }
}


@router.get("/speech-setup/server")
async def speech_setup_server_read(
    request: Request, current_user: Annotated[dict, Depends(get_current_user)]
) -> Response:
    """The speech server's address, for who may change it; anybody else is refused (#23314)."""
    permission = await permission_headers(request, current_user, slm_action.SPEECH_SERVER_READ)
    return await forward_to_main_backend(request, "voice/speech-setup/server", "Voice", extra_headers=permission)


@router.put("/speech-setup/server", openapi_extra=_SERVER_BODY)
async def speech_setup_server(request: Request, current_user: Annotated[dict, Depends(get_current_user)]) -> Response:
    """Save the speech server's address and model id (admin)."""
    return await _send_change(
        request, current_user, slm_action.SPEECH_SERVER, "voice/speech-setup/server", "Speech server changed"
    )


_OUTPUT_SERVER_PATH = "voice/speech-setup/output-server"
_TEXT = {"type": "string"}
_NAMES = {"type": "array", "items": _TEXT}
_OUTPUT_SERVER_FIELDS = {
    "base_url": _TEXT,
    "model_id": _TEXT,
    "voices": _NAMES,
    "default_voice": _TEXT,
    "languages": _NAMES,
}
_OUTPUT_SERVER_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": _OUTPUT_SERVER_FIELDS,
                    "required": list(_OUTPUT_SERVER_FIELDS),
                }
            }
        },
    }
}


@router.get("/speech-setup/output-server")
async def speech_output_server_read(
    request: Request, current_user: Annotated[dict, Depends(get_current_user)]
) -> Response:
    """The speech server that speaks, for who may change it; anybody else is refused (#23066)."""
    permission = await permission_headers(request, current_user, slm_action.SPEECH_OUTPUT_SERVER_READ)
    return await forward_to_main_backend(request, _OUTPUT_SERVER_PATH, "Voice", extra_headers=permission)


@router.put("/speech-setup/output-server", openapi_extra=_OUTPUT_SERVER_BODY)
async def speech_output_server_change(
    request: Request, current_user: Annotated[dict, Depends(get_current_user)]
) -> Response:
    """Save the speech server that speaks (admin)."""
    return await _send_change(
        request, current_user, slm_action.SPEECH_OUTPUT_SERVER, _OUTPUT_SERVER_PATH, "Speech output server changed"
    )


_MODEL_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"type": "object", "properties": {"model_id": {"type": "string"}}, "required": ["model_id"]}
            }
        },
    }
}


@router.get("/speech-models")
async def speech_models(request: Request, current_user: Annotated[dict, Depends(get_current_user)]) -> Response:
    """The optional speech models, their size, licence and state."""
    return await forward_to_main_backend(request, "voice/speech-models", "Voice")


@router.post("/speech-models/download", openapi_extra=_MODEL_BODY)
async def speech_model_download(request: Request, current_user: Annotated[dict, Depends(get_current_user)]) -> Response:
    """Start, or continue, downloading a model (admin)."""
    return await _send_change(
        request,
        current_user,
        slm_action.SPEECH_MODEL_DOWNLOAD,
        "voice/speech-models/download",
        "Speech model download started",
    )


@router.post("/speech-models/stop", openapi_extra=_MODEL_BODY)
async def speech_model_stop(request: Request, current_user: Annotated[dict, Depends(get_current_user)]) -> Response:
    """Stop a running download (admin)."""
    return await _send_change(
        request, current_user, slm_action.SPEECH_MODEL_STOP, "voice/speech-models/stop", "Speech model download stopped"
    )


@router.post("/speech-models/remove", openapi_extra=_MODEL_BODY)
async def speech_model_remove(request: Request, current_user: Annotated[dict, Depends(get_current_user)]) -> Response:
    """Delete a model's files from AutoBot (admin)."""
    return await _send_change(
        request,
        current_user,
        slm_action.SPEECH_MODEL_REMOVE,
        "voice/speech-models/remove",
        "Speech model removal asked for",
    )


@router.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    # Opaque multi-method catch-all stays out of OpenAPI: one function on five methods emits
    # duplicate operationIds (#12420). The frontend's call is the explicit route above (#22613).
    include_in_schema=False,
)
async def voice_proxy(
    path: str,
    request: Request,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> Response:
    """Proxy voice API calls to the main backend.

    Requires SLM admin authentication. Read-only for non-admin users.
    """
    if request.method != "GET" and not current_user.get("admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privilege required",
        )

    return await forward_to_main_backend(request, f"voice/{path}", "Voice")
