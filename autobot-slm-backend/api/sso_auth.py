# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SSO Authentication API

Public endpoints for SSO login flows (OAuth2, LDAP, SAML).
"""

import logging
import os
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from fastapi.responses import Response as RawResponse
from sqlalchemy.ext.asyncio import AsyncSession

from api.security import create_audit_log
from api.sso_deps import get_audit_db
from autobot_shared.db_session import POST_COMMIT_CALLBACKS, commit_and_run_post_commit
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.proxy_utils import get_client_ip
from autobot_shared.rate_limiter import RateLimiter
from config import settings
from models.schemas import TokenResponse
from services.auth import ADMIN_ONLY_DETAIL, auth_service
from services.sso_exchange_code import (
    ExchangeCodeUnavailableError,
    consume_exchange_code,
    issue_exchange_code,
)
from user_management.database import get_slm_db
from user_management.models.sso import SSOProviderType
from user_management.schemas.sso import (
    ActiveProviderResponse,
    LDAPLoginRequest,
    SSOLoginInitResponse,
)
from user_management.services.base_service import TenantContext
from user_management.services.sso_service import (
    SSOAuthenticationError,
    SSOProviderNotFoundError,
    SSOService,
    SSOServiceError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth/sso", tags=["sso-auth"])

# Rate limiters (Security: MVA-3397 M-1)
# SSO login initiation: 10 requests/minute per IP (provider enumeration prevention)
_sso_login_limiter = RateLimiter(
    scope_prefix="sso_login",
    default_tier="anonymous",
    requests_per_minute=10,
    requests_per_hour=300,
)

# OAuth callback: 20 requests/minute per IP (allow legitimate retries)
_sso_callback_limiter = RateLimiter(
    scope_prefix="sso_callback",
    default_tier="anonymous",
    requests_per_minute=20,
    requests_per_hour=600,
)

# LDAP login: 5 requests/minute per username (bruteforce protection)
_ldap_login_limiter = RateLimiter(
    scope_prefix="ldap_login",
    default_tier="anonymous",
    requests_per_minute=5,
    requests_per_hour=150,
)


def _get_allowed_callback_hosts() -> frozenset[str]:
    """Get allowed callback hosts for OAuth redirects (MVA-3542)."""
    hosts = {"localhost", "127.0.0.1"}
    external_url = os.getenv("SLM_EXTERNAL_URL", "")
    if external_url:
        try:
            parsed = urlsplit(external_url)
            hostname = (parsed.hostname or "").lower().rstrip(".")
            if hostname:
                hosts.add(hostname)
        except Exception as e:
            logger.warning("Failed to parse SLM_EXTERNAL_URL: %s", e)
    return frozenset(hosts)


_ALLOWED_CALLBACK_HOSTS = _get_allowed_callback_hosts()


_ALLOWED_CALLBACK_SCHEMES = frozenset({"http", "https"})


def _reject_callback(reason: str, **extra) -> None:
    """Log and raise the uniform 400 used by every _build_callback_url guard."""
    logger.error("OAuth callback rejected: %s", reason, extra=extra)
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid callback host")


def _build_callback_url(request: Request) -> str:
    """Build OAuth2 callback URL with security validation (MVA-3542)."""
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    raw_host = request.headers.get("x-forwarded-host", request.url.netloc) or ""

    # #13312: x-forwarded-proto is attacker-controlled like x-forwarded-host
    # below but was reaching the returned redirect_uri unvalidated
    # ("javascript" -> "javascript://host/...").
    if scheme.lower() not in _ALLOWED_CALLBACK_SCHEMES:
        _reject_callback("invalid scheme", scheme=scheme)

    # Block malicious characters (MVA-3542: SSRF/CRLF prevention)
    if any(c in raw_host for c in "@/\\#?"):
        _reject_callback("malicious characters", host=raw_host)

    # #13312: urlsplit() is lazy — .port re-parses on access and raises for a
    # non-numeric/out-of-range port, so it must stay inside this try or a
    # malformed port on this public, pre-auth endpoint 500s instead of 400ing.
    try:
        parsed = urlsplit(f"//{raw_host}")
        hostname = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except Exception as e:
        _reject_callback("parse failed", host=raw_host, error=str(e))

    # Validate hostname against allowlist
    if not hostname or hostname not in _ALLOWED_CALLBACK_HOSTS:
        _reject_callback("not in allowlist", hostname=hostname)

    # Reconstruct netloc from validated components
    netloc = hostname + (f":{port}" if port else "")
    return f"{scheme}://{netloc}/api/auth/sso/callback"


def _spa_url(route: str, query: str) -> str:
    """An SLM SPA route under the SLM base (#18892); a bare path is the USER app's."""
    return f"{settings.frontend_base_path}/{route}?{query}"


def _sso_callback_url(query: str) -> str:
    return _spa_url("sso-callback", query)


async def _audit_sso_login(audit_db: AsyncSession, user, provider_id: str, ip_address: str | None = None) -> None:
    """Record the login as what it was: a non-admin's is refused, not a success (#20628)."""
    try:
        await create_audit_log(
            audit_db,
            category="sso",
            action="auth.login",
            user_id=str(user.id),
            username=user.username,
            ip_address=ip_address,
            resource_type="sso_provider",
            resource_id=provider_id,
            success=bool(user.is_platform_admin),
            error_message=None if user.is_platform_admin else ADMIN_ONLY_DETAIL,
        )
        await audit_db.commit()
    except Exception as audit_err:
        logger.warning("SSO audit write failed: %s", audit_err)


async def _settle_role_sync(db: AsyncSession) -> None:
    """Commit the login's group->role sync and run its token revocation BEFORE this login mints its token (#20346).

    A demotion queues an epoch mark that is written after the commit. Written with lead 0 here, ahead of the
    mint, its epoch is at most the new token's ``iat``, so tokens minted before this login are refused and the
    one about to be minted is not. A failure propagates: no token is minted while the revocation is unconfirmed.
    """
    queued = db.info.get(POST_COMMIT_CALLBACKS)  # the list ``async_session_scope`` seeds
    if isinstance(queued, list) and queued:
        await commit_and_run_post_commit(db)


async def _redirect_with_session_code(user) -> RedirectResponse:
    """Mint the session for `user`, redirect with a one-time code, never the JWT (#18394)."""
    # #18322: mint from the provisioned User record itself. A stand-in lacked
    # `is_platform_admin`, so create_token_response raised; the role comes only from
    # the record (role_for_user), never from a default.
    if not user.is_platform_admin:  # #20628: the browser is mid-redirect, so say it there
        return RedirectResponse(url=_sso_callback_url("error=admin_only"), status_code=status.HTTP_302_FOUND)
    token_response = await auth_service.create_token_response(user)
    try:
        code = await issue_exchange_code(token_response.model_dump())
    except ExchangeCodeUnavailableError:
        return RedirectResponse(url=_sso_callback_url("error=sso_unavailable"), status_code=status.HTTP_302_FOUND)
    return RedirectResponse(url=_sso_callback_url(f"code={code}"), status_code=status.HTTP_302_FOUND)


@router.post("/exchange", response_model=TokenResponse)
async def exchange_sso_code(
    response: Response,
    code: str = Body(..., embed=True, min_length=1, max_length=256),
) -> TokenResponse:
    """Exchange a single-use SSO code for the session token (#18394)."""
    response.headers["Cache-Control"] = "no-store"
    try:
        payload = await consume_exchange_code(code)
    except ExchangeCodeUnavailableError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="SSO unavailable")
    if payload is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired code")
    return TokenResponse(**payload)


@router.get("/providers", response_model=list[ActiveProviderResponse])
async def list_active_providers(
    db: AsyncSession = Depends(get_slm_db),
) -> list[ActiveProviderResponse]:
    """List active SSO providers for login page."""
    context = TenantContext(is_platform_admin=False)
    sso_service = SSOService(db, context)

    providers, _ = await sso_service.list_providers(active_only=True)
    return [
        ActiveProviderResponse(
            id=str(p.id),
            name=p.name,
            provider_type=p.provider_type,
            is_social=p.is_social,
        )
        for p in providers
    ]


@router.get("/{provider_id}/login", response_model=SSOLoginInitResponse)
async def initiate_sso_login(
    provider_id: uuid.UUID,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_slm_db),
) -> SSOLoginInitResponse:
    """Initiate SSO login flow (OAuth2/SAML)."""
    # Rate limiting (MVA-3397 M-1): prevent provider enumeration and state exhaustion
    client_ip = get_client_ip(request, trusted_proxies=settings.trusted_proxies) or "unknown"
    rate_key = f"ip:{client_ip}"

    if not await _sso_login_limiter.acquire(rate_key):
        retry_after = await _sso_login_limiter.get_retry_after_seconds(rate_key)
        response.headers["Retry-After"] = str(retry_after)
        logger.warning(
            "SSO login rate limit exceeded for IP: %s",
            client_ip,
            extra={"ip": client_ip, "retry_after": retry_after},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
        )

    logger.info("Initiating SSO login for provider: %s", provider_id)
    context = TenantContext(is_platform_admin=False)
    sso_service = SSOService(db, context)

    try:
        provider = await sso_service.get_provider(provider_id)
        callback_url = _build_callback_url(request)

        if provider.provider_type in ("ldap", "active_directory"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="LDAP login requires POST to /auth/sso/ldap/login",
            )

        redirect_url, state = await sso_service.initiate_oauth_login(provider_id, callback_url)

        return SSOLoginInitResponse(
            provider_id=provider.id,
            provider_type=provider.provider_type,
            provider_name=provider.name,
            redirect_url=redirect_url,
            state=state,
        )
    except SSOProviderNotFoundError as e:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e
    except SSOServiceError as e:
        logger.error("Failed to initiate SSO login: %s", e)
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST) from e


@router.get("/callback")
async def oauth_callback(
    request: Request,
    response: Response,
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_slm_db),
    audit_db: AsyncSession = Depends(get_audit_db),
) -> RedirectResponse:
    """Handle OAuth2 callback."""
    # Rate limiting (MVA-3397 M-1): prevent callback replay attacks
    client_ip = get_client_ip(request, trusted_proxies=settings.trusted_proxies) or "unknown"
    rate_key = f"ip:{client_ip}"

    if not await _sso_callback_limiter.acquire(rate_key):
        retry_after = await _sso_callback_limiter.get_retry_after_seconds(rate_key)
        response.headers["Retry-After"] = str(retry_after)
        logger.warning(
            "SSO callback rate limit exceeded for IP: %s",
            client_ip,
            extra={"ip": client_ip, "retry_after": retry_after},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
        )

    logger.info("Processing OAuth2 callback")
    context = TenantContext(is_platform_admin=False)
    sso_service = SSOService(db, context)

    # provider_id_str starts empty; populated from the service tuple on success.
    # On failure the state is already consumed by complete_oauth_login so it is
    # unavailable — that is acceptable (resource_id="" for failure audit rows).
    provider_id_str = ""

    try:
        callback_url = _build_callback_url(request)
        user, resolved_provider_id = await sso_service.complete_oauth_login(code, state, callback_url)
        provider_id_str = str(resolved_provider_id)
        await _settle_role_sync(db)
        await _audit_sso_login(audit_db, user, provider_id_str, client_ip)

        return await _redirect_with_session_code(user)
    except (SSOAuthenticationError, SSOProviderNotFoundError) as e:
        logger.error("OAuth callback failed: %s", e)
        try:
            await create_audit_log(
                audit_db,
                category="sso",
                action="auth.login",
                ip_address=client_ip,
                resource_type="sso_provider",
                resource_id=provider_id_str,
                success=False,
                error_message=str(e),
            )
            await audit_db.commit()
        except Exception as audit_err:
            logger.warning("SSO audit write failed: %s", audit_err)
        return RedirectResponse(
            url=_spa_url("login", "error=sso_failed"),
            status_code=status.HTTP_302_FOUND,
        )


@router.post("/ldap/login", response_model=TokenResponse)
async def ldap_login(
    login_data: LDAPLoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_slm_db),
    audit_db: AsyncSession = Depends(get_audit_db),
) -> TokenResponse:
    """Authenticate via LDAP/Active Directory."""
    # Rate limiting (MVA-3397 M-1): prevent LDAP bruteforce attacks
    rate_key = f"username:{login_data.username}"

    if not await _ldap_login_limiter.acquire(rate_key):
        retry_after = await _ldap_login_limiter.get_retry_after_seconds(rate_key)
        response.headers["Retry-After"] = str(retry_after)
        logger.warning(
            "LDAP login rate limit exceeded for username: %s",
            login_data.username,
            extra={"username": login_data.username, "retry_after": retry_after},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
        )

    logger.info("LDAP login attempt for user: %s", login_data.username)
    context = TenantContext(is_platform_admin=False)
    sso_service = SSOService(db, context)
    provider_id_str = str(login_data.provider_id)

    try:
        user = await sso_service.authenticate_ldap(
            login_data.provider_id,
            login_data.username,
            login_data.password,
        )
        await _settle_role_sync(db)
        await _audit_sso_login(audit_db, user, provider_id_str)

        # #18322: the token is built from the provisioned User record itself. A stand-in
        # lacked `is_platform_admin`, so create_token_response raised; the role comes only
        # from the record (role_for_user), never from a default.
        # #13139: return the model itself rather than re-packing three of its
        # fields into a dict. The repack dropped `token`, which #12216 added so
        # a client written against the core backend reads the SLM JWT too --
        # every other SLM token-issuing route already emits it.
        return await auth_service.create_token_response(user)
    except SSOAuthenticationError as e:
        logger.error("LDAP login failed: %s", e)
        try:
            await create_audit_log(
                audit_db,
                category="sso",
                action="auth.login",
                username=login_data.username,
                resource_type="sso_provider",
                resource_id=provider_id_str,
                success=False,
                error_message=str(e),
            )
            await audit_db.commit()
        except Exception as audit_err:
            logger.warning("SSO audit write failed: %s", audit_err)
        raise fixed_refusal(status.HTTP_401_UNAUTHORIZED) from e
    except SSOProviderNotFoundError as e:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e


@router.get("/saml/slo")
@router.post("/saml/slo")
async def saml_slo_callback(
    request: Request,
    db: AsyncSession = Depends(get_slm_db),
    audit_db: AsyncSession = Depends(get_audit_db),
    SAMLRequest: str | None = Form(None),
    SAMLResponse: str | None = Form(None),
    RelayState: str | None = Form(None),
    SigAlg: str | None = Query(None),
    Signature: str | None = Query(None),
) -> RawResponse:
    """Handle SAML Single Logout (SLO) callback from the IdP (#10281).

    Accepts both HTTP-POST (form body) and HTTP-Redirect (query string) bindings.
    The IdP sends a LogoutRequest to initiate SLO or a LogoutResponse to complete
    an SP-initiated SLO.  We validate, terminate the local session, and return
    the appropriate SAML LogoutResponse or redirect.
    """
    from saml2 import BINDING_HTTP_POST, BINDING_HTTP_REDIRECT  # noqa: PLC0415

    client_ip = get_client_ip(request, trusted_proxies=settings.trusted_proxies) or "unknown"
    context = TenantContext(is_platform_admin=False)
    sso_service = SSOService(db, context)

    # Determine binding and payload
    if SAMLRequest or SAMLResponse:
        binding = BINDING_HTTP_POST
        xml_body = SAMLRequest or SAMLResponse
    else:
        # HTTP-Redirect: SAMLRequest/SAMLResponse arrive as query parameters
        binding = BINDING_HTTP_REDIRECT
        xml_body = request.query_params.get("SAMLRequest") or request.query_params.get("SAMLResponse")
        SigAlg = SigAlg or request.query_params.get("SigAlg")
        Signature = Signature or request.query_params.get("Signature")

    if not xml_body:
        logger.warning("SAML SLO callback received with no SAMLRequest or SAMLResponse (ip=%s)", client_ip)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing SAMLRequest or SAMLResponse")

    # Resolve the SAML provider — SLO does not carry a provider ID, look up by type
    providers, _ = await sso_service.list_providers(active_only=True)
    saml_providers = [p for p in providers if p.provider_type == SSOProviderType.SAML.value]
    if not saml_providers:
        logger.error("SAML SLO callback: no active SAML provider configured (ip=%s)", client_ip)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No active SAML provider")

    provider = saml_providers[0]

    try:
        success, redirect_url = sso_service.handle_saml_slo_callback(
            provider, xml_body, binding, sigalg=SigAlg, signature=Signature
        )
    except SSOAuthenticationError as exc:
        logger.warning("SAML SLO validation failed (ip=%s): %s", client_ip, exc)
        try:
            await create_audit_log(
                audit_db,
                category="sso",
                action="slo_callback_failed",
                ip_address=client_ip,
                resource_type="sso_provider",
                resource_id=str(provider.id),
                success=False,
                error_message=str(exc),
            )
            await audit_db.commit()
        except Exception as audit_err:
            # #13849: this was `pass`. Losing the audit record for a FAILED SLO
            # attempt is bad; losing the fact that it was lost is worse — absence
            # of evidence reads as evidence of absence during a review. Every
            # other audit-write handler in this file logs it, including the SLO
            # SUCCESS path directly below.
            logger.warning("SAML SLO audit write failed: %s", audit_err)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="SAML SLO validation failed") from exc

    try:
        await create_audit_log(
            audit_db,
            category="sso",
            action="slo_callback",
            ip_address=client_ip,
            resource_type="sso_provider",
            resource_id=str(provider.id),
            success=success,
        )
        await audit_db.commit()
    except Exception as audit_err:
        logger.warning("SAML SLO audit write failed: %s", audit_err)

    if redirect_url:
        return RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)
    return RawResponse(content="<p>Logged out</p>", status_code=status.HTTP_200_OK, media_type="text/html")


@router.post("/saml/callback")
async def saml_callback(
    SAMLResponse: str = Form(...),
    RelayState: str = Form(None),
    db: AsyncSession = Depends(get_slm_db),
    audit_db: AsyncSession = Depends(get_audit_db),
) -> RedirectResponse:
    """Handle SAML assertion callback."""
    logger.info("Processing SAML callback")
    context = TenantContext(is_platform_admin=False)
    sso_service = SSOService(db, context)

    # provider_id_str is populated once we validate the relay state via the
    # service.  On failure before that point it remains "".
    provider_id_str = ""

    try:
        provider_id, _ = await sso_service._validate_oauth_state(RelayState)
        provider_id_str = str(provider_id)
        user, _ = await sso_service.complete_saml_login(provider_id, SAMLResponse)
        await _settle_role_sync(db)

        try:
            await create_audit_log(
                audit_db,
                category="sso",
                action="auth.login",
                user_id=str(user.id),
                username=user.username,
                resource_type="sso_provider",
                resource_id=provider_id_str,
                success=True,
            )
            await audit_db.commit()
        except Exception as audit_err:
            logger.warning("SSO audit write failed: %s", audit_err)

        return await _redirect_with_session_code(user)
    except SSOAuthenticationError as e:
        logger.error("SAML callback failed: %s", e)
        try:
            await create_audit_log(
                audit_db,
                category="sso",
                action="auth.login",
                resource_type="sso_provider",
                resource_id=provider_id_str,
                success=False,
                error_message=str(e),
            )
            await audit_db.commit()
        except Exception as audit_err:
            logger.warning("SSO audit write failed: %s", audit_err)
        return RedirectResponse(
            url=_spa_url("login", "error=sso_failed"),
            status_code=status.HTTP_302_FOUND,
        )
