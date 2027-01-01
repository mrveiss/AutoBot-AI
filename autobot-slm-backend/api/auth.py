# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM Authentication API Routes

Canonical login endpoint for all SLM clients. Supports username or email
login, MFA challenges (Issue #576 Phase 5), and audit logging (Issue #998).
Consolidated from legacy auth.py and slm_auth.py in Issue #1922.
"""

import logging
import time
from datetime import timedelta
from typing import NoReturn
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from api.login_rate_limit import (
    enforce_login_rate_limit,
    record_failed_login,
    refuse_locked_username,
)
from api.security import create_audit_log
from autobot_shared.auth.jwt_core import _peek_alg, decode_jwt_no_verify_exp
from autobot_shared.auth.permissions import Permission
from autobot_shared.proxy_utils import get_client_ip
from autobot_shared.user_management.login_eligibility import login_refusal
from config import settings
from models.schemas import (
    MfaChallengeResponse,
    SlmAdminUserCreate,
    SlmAdminUserResponse,
    TokenRequest,
    TokenResponse,
)
from services.auth import ADMIN_ONLY_DETAIL, auth_service, get_current_user, get_slm_db, require_permission
from services.database import get_db
from services.token_denylist import revoke_jti
from user_management.models.sso import SSOProviderType, UserSSOLink
from user_management.models.user import User
from user_management.services import TenantContext, UserService

_bearer = HTTPBearer()

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


async def _get_raw_token(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(_bearer)],
) -> str:
    """Extract the raw bearer token string (for logout jti revocation)."""
    return credentials.credentials


def _create_mfa_challenge(user: User) -> MfaChallengeResponse:
    """Create MFA challenge response with temporary token (Issue #576 Phase 5).

    Args:
        user: User requiring MFA verification

    Returns:
        MfaChallengeResponse with temporary token
    """
    temp_token_data = {
        "sub": user.username,
        "mfa_pending": True,
        "user_id": str(user.id),
        "admin": user.is_platform_admin,
    }
    temp_token = auth_service.create_access_token(
        data=temp_token_data,
        expires_delta=timedelta(minutes=5),
    )
    logger.info("MFA challenge issued for user: %s", user.username)
    return MfaChallengeResponse(temp_token=temp_token)


async def _reject_failed_login(
    audit_db: AsyncSession, client_ip: str | None, username: str, locked_wait: int | None
) -> NoReturn:
    """Wrong password: 429 when the name is over its failed limit (not recorded again), else record + 401."""
    if locked_wait is not None:  # over the failed limit AND wrong: refused, not recorded again
        await refuse_locked_username(audit_db, client_ip, username, locked_wait)
    await record_failed_login(username)
    await create_audit_log(
        audit_db,
        category="authentication",
        action="auth.login",
        username=username,
        ip_address=client_ip,
        resource_type="session",
        description=f"Failed login attempt for '{username}'",
        request_method="POST",
        request_path="/api/auth/login",
        response_status=401,
        success=False,
        error_message="Invalid username or password",
    )
    await audit_db.commit()
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid username or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _refuse_non_admin(audit_db: AsyncSession, user, client_ip: str) -> None:
    """Record the refused login and raise 403: the SLM is for admins only (#20628)."""
    await create_audit_log(
        audit_db,
        category="authentication",
        action="auth.login",
        user_id=str(user.id),
        username=user.username,
        ip_address=client_ip,
        resource_type="session",
        description=f"Refused login for '{user.username}': not an administrator",
        request_method="POST",
        request_path="/api/auth/login",
        response_status=403,
        success=False,
        error_message=ADMIN_ONLY_DETAIL,
    )
    await audit_db.commit()
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ADMIN_ONLY_DETAIL)


@router.post(
    "/login",
    response_model=TokenResponse | MfaChallengeResponse,
)
async def login(
    http_request: Request,
    body: TokenRequest,
    db: Annotated[AsyncSession, Depends(get_slm_db)],
    audit_db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenResponse | MfaChallengeResponse:
    """Authenticate and get access token.

    Accepts username or email. Returns JWT token or MFA challenge.
    Records audit log entry (Issue #998). Consolidated in Issue #1922.
    """
    client_ip = get_client_ip(http_request, trusted_proxies=settings.trusted_proxies)
    # #20600: the address bucket is charged per attempt; the username bucket only counts failures
    locked_wait = await enforce_login_rate_limit(audit_db, client_ip, body.username)
    context = TenantContext(is_platform_admin=True)
    user_service = UserService(db, context)

    user = await user_service.authenticate(
        username_or_email=body.username,
        password=body.password,
    )

    if not user:
        await _reject_failed_login(audit_db, client_ip, body.username, locked_wait)

    if not user.is_platform_admin:  # #20628: before MFA, so a non-admin gets no challenge either
        await _refuse_non_admin(audit_db, user, client_ip)

    if user.mfa_enabled:
        await create_audit_log(
            audit_db,
            category="authentication",
            action="mfa_challenge_issued",
            user_id=str(user.id),
            username=user.username,
            ip_address=client_ip,
            resource_type="session",
            description=f"MFA challenge issued for '{user.username}'",
            request_method="POST",
            request_path="/api/auth/login",
            response_status=200,
            success=True,
        )
        await audit_db.commit()
        return _create_mfa_challenge(user)

    logger.info("User logged in: %s", user.username)
    await create_audit_log(
        audit_db,
        category="authentication",
        action="auth.login",
        user_id=str(user.id),
        username=user.username,
        ip_address=client_ip,
        resource_type="session",
        description=f"User '{user.username}' logged in successfully",
        request_method="POST",
        request_path="/api/auth/login",
        response_status=200,
        success=True,
    )
    await audit_db.commit()
    return await auth_service.create_token_response(user)


@router.post("/users", response_model=SlmAdminUserResponse)
async def create_user(
    user_data: SlmAdminUserCreate,
    db: Annotated[AsyncSession, Depends(get_slm_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_USERS_WRITE))],
) -> SlmAdminUserResponse:
    """Create a new user (admin only)."""
    return await auth_service.create_user(db, user_data)


@router.get("/me", response_model=dict)
async def get_current_user_info(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> dict:
    """Get current user information."""
    return {
        "username": current_user.get("sub"),
        "is_admin": current_user.get("admin", False),
        "user_type": "slm_admin",
    }


@router.get("/proxy-check", status_code=status.HTTP_204_NO_CONTENT)
async def proxy_check(
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_SYSTEM))],
) -> None:
    """nginx auth_request target for the /autobot-api/ internal-key gate (#16374).

    A side-effect-free membership check, deliberately separate from ``/me``:
    ``/me`` answers "is this a live SLM session?", which any backend login
    token satisfies by design (epic #10193) -- every read-only or non-admin
    user therefore passed the old gate too, and nginx then attached the
    trusted internal key that ``autobot-backend/auth_middleware.py`` treats
    as full admin. This answers "does this session hold the role the key
    actually confers?": 204 for a session whose role grants
    ``Permission.ADMIN_SYSTEM``, 403 for anyone authenticated but without it
    -- SUPERADMIN is admitted, since it holds admin's permissions (#19125),
    including ``ADMIN_SYSTEM`` -- and an unknown role resolves to USER, so it also fails closed. 401
    covers a missing Authorization header (the upstream ``HTTPBearer``'s
    ``auto_error=True`` raises it before this dependency runs) or an
    invalid/expired token (``get_current_user`` raises it). Returns no body
    either way -- an ``auth_request`` subrequest's body is discarded, only
    the status code is read.
    """
    return None


def _build_end_session_url(link: "UserSSOLink") -> str | None:
    """Return the IdP end-session URL for *link*, or None if not configured."""
    endpoint = link.provider.config.get("end_session_endpoint") if link and link.provider else None
    if not endpoint:
        return None
    params: dict[str, str] = {}
    post_logout = link.provider.config.get("post_logout_redirect_uri")
    if post_logout:
        params["post_logout_redirect_uri"] = post_logout
    id_token = (link.sso_metadata or {}).get("id_token")
    if id_token:
        params["id_token_hint"] = id_token
    if not params:
        return endpoint
    separator = "&" if "?" in endpoint else "?"
    return f"{endpoint}{separator}{urlencode(params)}"


async def _get_user_sso_link(db: AsyncSession, username: str) -> "UserSSOLink | None":
    """Return the first active SSO link for *username*, or None."""
    user = await auth_service.get_user_by_username(db, username)
    if user is None:
        return None
    result = await db.execute(select(UserSSOLink).where(UserSSOLink.user_id == user.id).limit(1))
    return result.scalar_one_or_none()


async def _build_sso_logout_url(link: "UserSSOLink | None", db: AsyncSession, username: str) -> str | None:
    """Return IdP logout URL for the user's SSO link, branching on provider type.

    - SAML providers: call initiate_saml_logout() to build a signed LogoutRequest redirect.
    - OIDC providers: return the end_session_endpoint URL (OIDC RP-initiated logout).
    - No link or unknown type: return None.
    """
    if not link:
        return None
    provider_type = getattr(link.provider, "provider_type", None) if link.provider else None
    if provider_type == SSOProviderType.SAML.value:
        return await _initiate_saml_slo(db, username)
    return _build_end_session_url(link)


async def _initiate_saml_slo(db: AsyncSession, username: str) -> str | None:
    """Look up the user's SAML NameID and build an SP-initiated SLO redirect URL."""
    from user_management.services.sso_service import SSOService  # noqa: PLC0415

    context = TenantContext(is_platform_admin=False)
    sso_service = SSOService(db, context)
    try:
        name_id, provider = await sso_service.get_saml_name_id_for_user(username)
        if name_id is None or provider is None:
            return None
        return sso_service.initiate_saml_logout(provider, name_id)
    except Exception:
        logger.warning("SAML SLO initiation failed for user=%s", username, exc_info=True)
        return None


@router.post("/logout")
async def logout(
    http_request: Request,
    current_user: Annotated[dict, Depends(get_current_user)],
    token: Annotated[str, Depends(_get_raw_token)],
    slm_db: Annotated[AsyncSession, Depends(get_slm_db)],
    audit_db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Revoke the presented token and return IdP logout URL if applicable.

    - Denylists the token's ``jti`` in the SLM's PostgreSQL (HS256 tokens only, #18663).
    - Queries the user's SSO link for an ``end_session_endpoint``.
    - Returns ``{"logout_url": "<url>"}`` (url may be null when not SSO-linked).
    """
    client_ip = get_client_ip(http_request, trusted_proxies=settings.trusted_proxies)
    username = current_user.get("sub", "unknown")

    # Revoke the jti if this is an HS256 token with a jti claim
    if _peek_alg(token) == "HS256":
        try:
            claims = decode_jwt_no_verify_exp(token, secret=settings.secret_key)
            jti = claims.get("jti")
            exp = claims.get("exp")
            if jti and exp:
                ttl = max(1, int(exp) - int(time.time()))
                await revoke_jti(jti, ttl_seconds=ttl)
        except Exception:
            logger.warning("logout: could not decode token for jti revocation (user=%s)", username)

    # Audit the logout event
    await create_audit_log(
        audit_db,
        category="authentication",
        action="auth.logout",
        username=username,
        ip_address=client_ip,
        resource_type="session",
        description=f"User '{username}' logged out",
        request_method="POST",
        request_path="/api/auth/logout",
        response_status=200,
        success=True,
    )
    await audit_db.commit()

    logger.info("User logged out: %s", username)

    # SSO RP-initiated logout: branch on provider type
    link = await _get_user_sso_link(slm_db, username)
    logout_url = await _build_sso_logout_url(link, slm_db, username)
    return {"logout_url": logout_url}


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_slm_db)],
) -> TokenResponse:
    """Refresh access token."""
    username = current_user.get("sub")
    user = await auth_service.get_user_by_username(db, username)

    if not user or login_refusal(user) is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    return await auth_service.create_token_response(user)
