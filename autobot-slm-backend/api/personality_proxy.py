# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Personality API Proxy

Proxies personality profile requests to the main AutoBot backend.
Validates SLM admin JWT for mutating operations.

The main backend personality API lives at /api/personality/* on the main backend server.
This proxy authenticates via X-Internal-API-Key so the main backend can trust
requests originating from the SLM admin without requiring a main-backend JWT.

Related Issue: #1145
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response

from services.auth import get_current_user
from services.main_backend_client import forward_to_main_backend  # #20760: the one client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/personality", tags=["personality-proxy"])

_MUTATION_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

CurrentUser = Annotated[dict, Depends(get_current_user)]


# The root "/" handler is declared FIRST: Starlette tries routes in registration order and
# "{path:path}" matches the empty string, so declared the other way round the root handler never ran (#17325).
@router.api_route(
    "/",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    include_in_schema=False,
)
async def personality_proxy_root(
    request: Request,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> Response:
    """Handle root /personality/ path (e.g. /personality/toggle)."""
    if request.method in _MUTATION_METHODS and not current_user.get("admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privilege required",
        )

    return await forward_to_main_backend(request, "personality/", "Personality")


async def _forward(request: Request, current_user: dict, upstream: str) -> Response:
    """Admin-gate mutating methods, then forward ``upstream`` to the main backend."""
    if request.method in _MUTATION_METHODS and not current_user.get("admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privilege required",
        )
    return await forward_to_main_backend(request, upstream, "Personality")


# Explicit single-method routes for the endpoints the SLM frontend calls, so each is in the OpenAPI
# schema with its real method and a unique operationId (#22613). They precede the catch-all below.
@router.get("/profiles")
async def personality_list_profiles(request: Request, current_user: CurrentUser) -> Response:
    """Forward the profile-listing request to the main backend personality service."""
    return await _forward(request, current_user, "personality/profiles")


@router.post("/profiles")
async def personality_create_profile(request: Request, current_user: CurrentUser) -> Response:
    """Create a personality profile (admin)."""
    return await _forward(request, current_user, "personality/profiles")


@router.get("/profiles/{profile_id}")
async def personality_get_profile(profile_id: str, request: Request, current_user: CurrentUser) -> Response:
    """Fetch one personality profile."""
    return await _forward(request, current_user, f"personality/profiles/{profile_id}")


@router.put("/profiles/{profile_id}")
async def personality_update_profile(profile_id: str, request: Request, current_user: CurrentUser) -> Response:
    """Update a personality profile (admin)."""
    return await _forward(request, current_user, f"personality/profiles/{profile_id}")


@router.delete("/profiles/{profile_id}")
async def personality_delete_profile(profile_id: str, request: Request, current_user: CurrentUser) -> Response:
    """Delete a personality profile (admin)."""
    return await _forward(request, current_user, f"personality/profiles/{profile_id}")


@router.post("/profiles/{profile_id}/activate")
async def personality_activate_profile(profile_id: str, request: Request, current_user: CurrentUser) -> Response:
    """Activate a personality profile (admin)."""
    return await _forward(request, current_user, f"personality/profiles/{profile_id}/activate")


@router.post("/profiles/{profile_id}/reset")
async def personality_reset_profile(profile_id: str, request: Request, current_user: CurrentUser) -> Response:
    """Reset a personality profile to its defaults (admin)."""
    return await _forward(request, current_user, f"personality/profiles/{profile_id}/reset")


@router.get("/status")
async def personality_status(request: Request, current_user: CurrentUser) -> Response:
    """Personality enabled flag and active profile id."""
    return await _forward(request, current_user, "personality/status")


@router.get("/active")
async def personality_active(request: Request, current_user: CurrentUser) -> Response:
    """The active personality profile."""
    return await _forward(request, current_user, "personality/active")


@router.post("/toggle")
async def personality_toggle(request: Request, current_user: CurrentUser) -> Response:
    """Enable or disable personality (admin)."""
    return await _forward(request, current_user, "personality/toggle")


@router.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    # Opaque multi-method catch-all stays out of OpenAPI: one function on five methods emits
    # duplicate operationIds (invalid spec / un-typecheckable types, #12420). The endpoints the
    # frontend calls are the explicit single-method routes above (#22613).
    include_in_schema=False,
)
async def personality_proxy(
    path: str,
    request: Request,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> Response:
    """Proxy personality API calls to the main backend.

    Requires SLM admin for mutating methods (POST/PUT/DELETE/PATCH).
    All authenticated SLM users may call read methods (GET).
    """
    if request.method in _MUTATION_METHODS and not current_user.get("admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privilege required",
        )

    return await forward_to_main_backend(request, f"personality/{path}", "Personality")
