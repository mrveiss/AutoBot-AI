# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The permission the SLM's speech page sends with a change to the backend's speech setup (#24187).

Minted only for a live session of an account that is, at this moment, a usable administrator in the SLM's
database. ``get_current_user`` has already refused a logged-out or outdated session; this asks the account
again, because a session outlives a change to it. An account the SLM cannot find is not given one.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import HTTPException, Request, status

from autobot_shared.auth import slm_action
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.login_eligibility import login_refusal
from config import settings
from services.auth import auth_service
from user_management.database import get_slm_db

logger = get_logger(__name__)

NOT_AN_ADMINISTRATOR_DETAIL = (
    "This SLM account is not an active administrator account, so it cannot change the speech setup. "
    "Ask an SLM administrator."
)
NO_ACCOUNT_DETAIL = (
    "This sign-in has no account in the SLM's own user database, so it cannot be confirmed as an administrator. "
    "Sign in with an SLM administrator account, or ask an SLM administrator to add one for you under "
    "Settings, Users (Add SLM Admin)."
)
NO_SIGNING_KEY_DETAIL = "The SLM has no signing secret to share with AutoBot"
NO_DATABASE_DETAIL = "The account could not be checked. Try again."


async def _slm_account(username: str) -> Any:
    async with asynccontextmanager(get_slm_db)() as db:
        return await auth_service.get_user_by_username(db, username)


async def permission_headers(request: Request, current_user: dict, action: str) -> dict[str, str]:
    """The header that lets the backend accept this one request, or the refusal."""
    username = str(current_user.get("sub") or "")
    try:
        user = await _slm_account(username) if username else None
    except Exception as exc:
        logger.error("Speech setup change: the account could not be read: %s", type(exc).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_DATABASE_DETAIL) from exc
    if user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=NO_ACCOUNT_DETAIL)
    if login_refusal(user) is not None or user.is_platform_admin is not True:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=NOT_AN_ADMINISTRATOR_DETAIL)
    if not settings.secret_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_SIGNING_KEY_DETAIL)
    token = slm_action.mint_slm_action(settings.secret_key, subject=username, action=action, body=await request.body())
    return {slm_action.SLM_ACTION_HEADER: token}
