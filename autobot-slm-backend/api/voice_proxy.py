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

from services.auth import get_current_user
from services.main_backend_client import forward_to_main_backend  # #20760: the one client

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
