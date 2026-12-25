# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Browser MCP API Routes

Proxy endpoints for the SLM admin browser tool (BrowserTool.vue).
Forwards requests to the browser worker.
Related to Issue #1120.
"""

import logging
import os
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from autobot_shared.auth.permissions import Permission
from autobot_shared.ssot_config import config as _ssot_config
from services.auth import get_current_user, require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/browser/mcp", tags=["browser"])

BROWSER_WORKER_URL = os.getenv("BROWSER_WORKER_URL", "")  # noqa: ssot-fallback


class NavigateBrowserRequest(BaseModel):
    url: str


@router.get("/status")
async def browser_status(
    _: Annotated[dict, Depends(get_current_user)],
) -> dict:
    """Return status of the persistent browser page."""
    try:
        async with httpx.AsyncClient(timeout=_ssot_config.timeout.http) as client:
            response = await client.get(f"{BROWSER_WORKER_URL}/status")
            response.raise_for_status()
            return response.json()
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="Browser worker unavailable")
    except Exception as exc:
        logger.error("Browser status error: %s", exc)
        raise HTTPException(status_code=502, detail="Upstream service unavailable")


@router.post("/navigate")
async def browser_navigate(
    body: NavigateBrowserRequest,
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_SYSTEM))],
) -> dict:
    """Navigate the persistent browser page to a URL.

    Handles javascript: scheme shortcuts used by BrowserTool.vue for
    back/forward/refresh operations.
    """
    try:
        async with httpx.AsyncClient(timeout=35.0) as client:
            response = await client.post(
                f"{BROWSER_WORKER_URL}/navigate",
                json={"url": body.url},
            )
            response.raise_for_status()
            return response.json()
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="Browser worker unavailable")
    except Exception as exc:
        logger.error("Browser navigate error: %s", exc)
        raise HTTPException(status_code=502, detail="Upstream service unavailable")


@router.post("/screenshot")
async def browser_screenshot(
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_SYSTEM))],
) -> dict:
    """Capture a screenshot of the current browser page as base64 PNG."""
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{BROWSER_WORKER_URL}/screenshot",
                json={},
            )
            response.raise_for_status()
            return response.json()
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="Browser worker unavailable")
    except Exception as exc:
        logger.error("Browser screenshot error: %s", exc)
        raise HTTPException(status_code=502, detail="Upstream service unavailable")
