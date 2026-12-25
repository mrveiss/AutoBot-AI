# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One password change for both routes (#23797).

``POST /auth/change-password`` (the profile window) and the user-management route end here: the same attempt
limits, current-password check, commit and error answers.
"""

import uuid

from fastapi import HTTPException, status

from autobot_shared.logging_manager import get_logger
from autobot_shared.rate_limiter import RateLimiter
from autobot_shared.user_management.base_service import TenantContext
from autobot_shared.user_management.password_epoch import PasswordEpochWriteError
from autobot_shared.user_management.user_service_errors import InvalidCredentialsError, UserNotFoundError
from user_management.middleware.rate_limit import (
    SESSION_MAX_ATTEMPTS,
    SESSION_WINDOW_SECONDS,
    RateLimitExceeded,
    TargetedPasswordChangeRateLimiter,
)
from user_management.models import User
from user_management.services.user_service import UserService

logger = get_logger(__name__)

#: Attempts counted as they arrive, so guesses sent at once cannot all pass: the targeted limiter only counts a
#: failure after the password was checked. Global (cross-worker), fails open when Redis is down (#18087).
_attempt_limiter = RateLimiter("password_change_session", log_label="password_change_session")

#: Auth methods that stand for a person who signed in to an account.
_ACCOUNT_AUTH_METHODS = ("jwt", "session")


async def _count_attempt(user_id: uuid.UUID, actor_id: uuid.UUID) -> None:
    """429 once *actor_id* has tried *user_id*'s password change too often in the window."""
    key = f"{actor_id}:{user_id}"
    if not await _attempt_limiter.acquire_window(key, SESSION_MAX_ATTEMPTS, SESSION_WINDOW_SECONDS):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many password change attempts. Please try again in {SESSION_WINDOW_SECONDS // 60} minutes.",
        )


async def _find_account(user_service: UserService, user_data: dict) -> User | None:
    """The account behind *user_data*: by ``user_id`` when it carries one, else by the signed-in name.

    A ``user_id`` that matches no account is not looked up by name: the name may belong to a newer account.
    """
    account_id = user_data.get("user_id")
    if not account_id:
        return await user_service.get_user_by_username_for_auth(str(user_data.get("username") or ""))
    try:
        return await user_service.get_user(uuid.UUID(str(account_id)))
    except ValueError:
        return None


async def resolve_own_account(session, user_data: dict) -> tuple[UserService, User]:
    """The caller's own account and a service acting as them, from what the server resolved, never the request.

    Raises:
        HTTPException: 401 the token names two subjects, 403 the sign-in is not to an account,
            404 no such account, 400 the account has no password here
    """
    if user_data.get("auth_method") not in _ACCOUNT_AUTH_METHODS:  # development header, authentication off
        raise HTTPException(status_code=403, detail="Sign in with your password to change it")
    username, subject = user_data.get("username"), user_data.get("sub")
    if not username or (subject and subject != username):  # revocation reads ``sub`` first (#19174)
        raise HTTPException(status_code=401, detail="Unable to identify user")

    account = await _find_account(UserService(session), user_data)
    if account is None:  # includes a name that exists only in security_config.allowed_users
        raise HTTPException(status_code=404, detail="User not found in system")
    if not account.password_hash:  # nothing to check the current password against
        raise HTTPException(status_code=400, detail="This account has no password of its own to change")
    return UserService(session, TenantContext(org_id=account.org_id, user_id=account.id)), account


async def _clear_failed_attempts(
    limiter: TargetedPasswordChangeRateLimiter, user_id: uuid.UUID, actor_id: uuid.UUID
) -> None:
    """The change is committed, so a counter that cannot be cleared must not turn it into an error."""
    try:
        await limiter.record_attempt(user_id, success=True, actor_id=actor_id)
    except Exception as e:
        logger.warning("Password changed, but its attempt counter was not cleared: %s", type(e).__name__)


async def apply_password_change(
    user_service: UserService,
    limiter: TargetedPasswordChangeRateLimiter,
    *,
    user_id: uuid.UUID,
    actor_id: uuid.UUID,
    current_password: str | None,
    new_password: str,
    require_current: bool,
    current_token: str | None = None,
) -> None:
    """Change *user_id*'s password and commit it before returning.

    Raises:
        HTTPException: 429 too many attempts, 404 no such user, 401 wrong current password,
            503 the old sessions could not be ended, so nothing was changed
    """
    try:
        await limiter.check_rate_limit(user_id, actor_id=actor_id)
    except RateLimitExceeded as exc:  # its message holds only the retry window
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    await _count_attempt(user_id, actor_id)
    try:
        await user_service.change_password(
            user_id=user_id,
            current_password=current_password,
            new_password=new_password,
            require_current=require_current,
            current_token=current_token,
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User {user_id} not found") from exc
    except InvalidCredentialsError as exc:
        await limiter.record_attempt(user_id, success=False, actor_id=actor_id)
        raise HTTPException(status_code=401, detail="Current password is incorrect") from exc
    except PasswordEpochWriteError as exc:  # raised before the commit: the session scope rolls back
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Password not changed: the sessions opened with it could not be ended. Try again.",
        ) from exc
    await user_service.session.commit()  # success is only answered for a committed password
    await _clear_failed_attempts(limiter, user_id, actor_id)
