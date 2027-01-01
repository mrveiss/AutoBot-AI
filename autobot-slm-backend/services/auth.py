# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM Authentication Service

JWT-based authentication and user management.

Token verification strategy (#10197, epic #10193)
--------------------------------------------------
The SLM accepts tokens from two issuers during the migration window:

1. **Authority RS256 tokens** — issued by autobot-backend, signed with an RSA
   private key.  Verified here using the authority's public key fetched from its
   JWKS endpoint (Pattern B — SLM never holds the private key).  Claims are
   normalized to a common shape.

2. **Legacy SLM HS256 tokens** — issued by this service via
   ``create_access_token``.  Verified with ``settings.secret_key`` as before.

Routing is done by reading the ``alg`` header from the unverified JWT — an
RS256 token is NEVER verified with the HS256 secret, and vice-versa.  The
shared ``autobot_shared.auth.jwt_core`` algorithm-confusion guard applies on
every verification call, so ``alg=none`` and cross-algorithm attacks are
rejected before PyJWT is invoked.
"""

import asyncio
import secrets
from datetime import timedelta
from typing import Awaitable, Callable, NoReturn

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.auth.interactive_principal import is_purpose_bound
from autobot_shared.auth.internal_api_key import verify_internal_api_key  # noqa: F401 (re-export)
from autobot_shared.auth.jwt_core import _peek_alg, decode_jwt_or_none, encode_jwt, hash_password
from autobot_shared.auth.permission_evaluator import evaluate_permission
from autobot_shared.auth.permission_gate import PermissionGate
from autobot_shared.auth.permissions import Permission, is_admin_role
from autobot_shared.auth.revocation_unavailable import revocation_unavailable_error
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc
from autobot_shared.user_management.login_eligibility import login_refusal
from autobot_shared.user_management.password_epoch import (
    MalformedTokenClaims,
    is_token_revoked_by_password_change,
)
from autobot_shared.user_management.schemas.user import refuse_reserved_username
from config import settings
from models.schemas import SlmAdminUserCreate, SlmAdminUserResponse, TokenResponse
from services.api_key_audit import AUDIT_UNAVAILABLE_DETAIL, AuditUnavailable, audit_key_request
from services.api_key_authority import legacy_grace_deadline, role_for_user
from services.api_key_routes import mark_key_permission
from services.playbook_access import playbook_principal
from services.token_denylist import is_jti_revoked
from user_management.database import get_slm_db  # noqa: F401 -- re-exported for api.auth
from user_management.models.user import User

try:  # redis-py exceptions do NOT inherit builtin ConnectionError/OSError
    from redis.exceptions import RedisError as _RedisError
except ImportError:  # pragma: no cover - redis is a hard dep in deployments
    _RedisError = ConnectionError  # type: ignore[assignment,misc]

logger = get_logger(__name__)

security = HTTPBearer()

# #16387: the narrow set of failure modes a revocation check can
# raise -- the client's own error type plus the connection/timeout errors it
# can surface. Deliberately NOT `except Exception`: a check that cannot run
# must be told apart from a genuine "not revoked" answer, and a blanket catch
# would also swallow real bugs and relabel them as store outages. The SLM's own
# stores (#18663) raise ConnectionError/TimeoutError; RedisError stays for the RS256 path.
_REVOCATION_CHECK_FAILURES = (asyncio.TimeoutError, ConnectionError, OSError, _RedisError)


class AuthService:
    """Handles authentication and authorization."""

    def hash_password(self, password: str) -> str:
        """Hash a password."""
        return hash_password(password)

    def create_access_token(self, data: dict, expires_delta: timedelta | None = None) -> str:
        """Create a JWT access token.

        Every SLM-minted HS256 token receives a unique ``jti`` claim so that
        individual tokens can be revoked via the jti denylist (the SLM's PostgreSQL, #18663) without
        invalidating other tokens issued to the same user.  Revocation is
        enforced on the async decode path (``decode_token_async``).
        The sync ``decode_token`` path does not check the denylist — see its docstring.
        """
        payload = dict(data)
        payload.setdefault("jti", secrets.token_urlsafe(16))
        default_delta = timedelta(minutes=settings.access_token_expire_minutes)
        return encode_jwt(
            payload,
            secret=settings.secret_key,
            expires_delta=expires_delta if expires_delta is not None else default_delta,
        )

    def decode_token(self, token: str) -> dict | None:
        """Decode and validate a JWT token (synchronous HS256 path only).

        Routes by ``alg`` header:
        - HS256 → legacy SLM token; verified with ``settings.secret_key``.
        - RS256 → authority token; cannot be verified synchronously (JWKS fetch
          is async).  Returns ``None`` so that callers with async context use
          ``decode_token_async`` instead.  Logs a debug note to avoid silent
          confusion in WebSocket / other sync call sites.

        Use ``decode_token_async`` in async contexts — it handles both alg
        values and performs JWKS key lookup for RS256 tokens.

        **Revocation note:** ``jti`` denylist checks are async (a database query).
        This sync path does NOT check the denylist.  Token revocation is
        enforced on the async HTTP auth path via ``decode_token_async``.
        """
        alg = _peek_alg(token)
        if alg == "RS256":
            # RS256 verification is async; sync callers get None and should
            # migrate to decode_token_async.  This is not a security hole —
            # the token is simply treated as unverified rather than accepted.
            logger.debug("decode_token (sync) received RS256 token; use decode_token_async in async contexts")
            return None
        return decode_jwt_or_none(token, settings.secret_key)

    async def decode_token_async(self, token: str) -> dict | None:
        """Decode and validate a JWT token in an async context.

        Routes by ``alg`` header:
        - RS256 → authority token; fetches/caches JWKS from the authority
          endpoint and verifies via ``jwt_core.decode_jwt(public_key=...)``.
          Never falls back to HS256 for an RS256 token.
        - HS256 → legacy SLM token; verified with ``settings.secret_key``.
        - Any other / ``none`` → rejected (algorithm-confusion guard).

        Returns the normalized claims dict, or ``None`` when the token is
        absent, malformed, expired, or actually revoked.

        Raises ``HTTPException`` (503 ``revocation_check_unavailable`` + ``Retry-After``,
        #18892; a 401 would make clients log a valid session out) when a revocation check itself cannot run --
        the HS256 jti denylist or the password-epoch check -- because its store
        (the SLM's PostgreSQL since #18663) could not answer. Fail CLOSED (#16387): the caller must not treat "could not
        check" as "not revoked".
        """
        alg = _peek_alg(token)

        if alg == "RS256":
            from services.jwks_verifier import verify_authority_token

            return await verify_authority_token(token)

        if alg == "HS256":
            claims = decode_jwt_or_none(token, settings.secret_key)
            if claims is None:
                return None
            jti = claims.get("jti")
            if jti:
                try:
                    revoked = await is_jti_revoked(jti)
                except _REVOCATION_CHECK_FAILURES as exc:
                    # #16387: fail CLOSED. The jti denylist is the only record
                    # of a logged-out or leaked-credential token; if its store
                    # cannot answer we cannot tell "not revoked" from
                    # "unknown", so the token is denied rather than honoured.
                    # This also gates the backend admin path reached through
                    # the SLM proxy (#16374) -- a Redis outage takes that path
                    # down too, which is the accepted trade-off (#16387).
                    logger.error(
                        "decode_token_async: jti denylist check failed (%s); denying token",
                        exc.__class__.__name__,
                    )
                    raise revocation_unavailable_error() from exc
                if revoked:
                    logger.warning("decode_token_async: HS256 token with jti=%r is revoked", jti)
                    return None

            # #12924: the jti denylist revokes one token at a time and there is
            # no user->jti index, so it cannot express "every session opened
            # with the old password". The epoch check does that in one lookup.
            try:
                password_revoked = await is_token_revoked_by_password_change(claims)
            except MalformedTokenClaims:
                # #18892: an unreadable iat is a bad credential, not a store outage -- 401, never 503.
                logger.warning("decode_token_async: token iat is malformed; rejecting token")
                return None
            except _REVOCATION_CHECK_FAILURES as exc:
                # #16387: same fail-closed reasoning as the jti check above --
                # a token this check cannot clear is denied, not honoured.
                logger.error(
                    "decode_token_async: password-epoch check failed (%s); denying token",
                    exc.__class__.__name__,
                )
                raise revocation_unavailable_error() from exc
            if password_revoked:
                return None

            return claims

        # alg=none or unsupported — reject
        logger.warning("decode_token_async: rejecting token with unsupported alg=%r", alg)
        return None

    async def create_user(self, db: AsyncSession, user_data: SlmAdminUserCreate) -> SlmAdminUserResponse:
        """Create a new user; a reserved name raises ``ReservedUsernameError`` here, whoever the caller (#22420)."""
        refuse_reserved_username(user_data.username)
        # Case-insensitive, like the shared service: a legacy mixed-case row must still block (#18715).
        # limit(1): two legacy variants (``mixed`` and ``Mixed``) must still yield 400, not MultipleResultsFound.
        stmt = select(User).where(func.lower(User.username) == user_data.username).limit(1)
        result = await db.execute(stmt)
        if result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Username already exists",
            )

        user = User(
            email=f"{user_data.username}@slm.local",
            username=user_data.username,
            password_hash=self.hash_password(user_data.password),
            is_platform_admin=user_data.is_admin,
            is_active=True,
            is_verified=False,
            mfa_enabled=False,
            preferences={},
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)

        return SlmAdminUserResponse.model_validate(user)

    async def get_user_by_username(self, db: AsyncSession, username: str) -> User | None:
        """Get a user by username."""
        result = await db.execute(select(User).where(User.username == username))
        return result.scalar_one_or_none()

    async def create_token_response(self, user: User) -> TokenResponse:
        """Create a token response for a user. Every SLM session starts here, so only admins get one (#20628)."""
        if not user.is_platform_admin:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ADMIN_ONLY_DETAIL)
        role = role_for_user(user.is_platform_admin).value
        access_token = self.create_access_token(
            data={"sub": user.username, "admin": user.is_platform_admin, "role": role}
        )
        return TokenResponse(
            access_token=access_token,
            token_type="bearer",  # nosec B106  # standard OAuth2 token type
            expires_in=settings.access_token_expire_minutes * 60,
        )


auth_service = AuthService()


#: #20628: the SLM is a server admin panel, for admins only.
ADMIN_ONLY_DETAIL = "This console is for administrators."


def is_admin_session(payload: dict) -> bool:
    """Whether a decoded token belongs to an admin. A token that doesn't say is not an admin's."""
    return payload.get("admin") is True or is_admin_role(payload.get("role"))


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security), request: Request = None
) -> dict:
    """The current user, from an authority RS256 token (verified via JWKS) or a legacy SLM HS256 one.

    Routing is by the JWT ``alg`` header, so algorithm-confusion attacks are structurally prevented.
    """
    if service := await playbook_principal(request, credentials.credentials, settings.secret_key):  # #20248
        return service
    token = credentials.credentials
    payload = await auth_service.decode_token_async(token)

    # #18321: a token minted for another purpose -- the MFA-pending temp token issued
    # BEFORE the second factor, a service token -- is never a session. One choke point,
    # the shared #17049 predicate; only api/mfa.py accepts the MFA-pending token.
    if payload and is_purpose_bound(payload):
        logger.warning("get_current_user: refusing a purpose-bound token for sub=%r", payload.get("sub"))
        payload = None

    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # #20628: a session from before this rule, or one the main app minted, may be a non-admin's.
    if not is_admin_session(payload):
        logger.warning("get_current_user: refusing a non-admin session for sub=%r", payload.get("sub"))
        from services.refused_session_audit import note_refused_session  # #20664

        await note_refused_session(payload.get("sub"))
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ADMIN_ONLY_DETAIL)

    return payload


# The one shared gate (#18263): the decision is
# ``autobot_shared.auth.permission_evaluator`` (role grant UNION DB custom-role grants,
# AND API-key scope narrowing); a denial is audited and answered 403, a missing caller 401.
# ``require_permission`` / ``require_any_permission`` are re-exported under the names every
# route already imports, so this service defines neither.
def _wire_rbac() -> None:
    """Import this service's RBAC shim, which calls ``configure_rbac`` (DB grants, deny audit)."""
    import user_management.middleware.rbac_middleware  # noqa: F401, PLC0415


_permission_gate = PermissionGate(get_current_user, wire_rbac=_wire_rbac)
require_permission = _permission_gate.require_permission
require_any_permission = _permission_gate.require_any_permission


# Optional bearer: unlike ``security`` (auto_error=True), this returns None
# instead of 401 when no Authorization header is present, so a machine caller
# authenticating via the internal API key is not rejected first (#11450).
_optional_security = HTTPBearer(auto_error=False)


async def _internal_key_or_user(
    x_internal_api_key: str | None,
    credentials: HTTPAuthorizationCredentials | None,
    extra_gate: Callable[[dict], Awaitable[dict]] | None = None,
    request: Request | None = None,
) -> dict:
    """The one internal-key-or-admin-session decision behind both dependencies below.

    A valid ``AUTOBOT_INTERNAL_API_KEY`` (``verify_internal_api_key``, the single key check) authenticates
    the machine caller; every other caller must present a session that ``get_current_user`` accepts
    (admin, #20631). ``extra_gate(user)``, when given, is awaited on that user and its result returned.
    """
    if verify_internal_api_key(x_internal_api_key):
        return {"internal_service": True, "role": "service"}
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    current_user = await get_current_user(credentials, request)
    return await extra_gate(current_user) if extra_gate else current_user


async def require_service_management_or_internal(
    request: Request,
    x_internal_api_key: str | None = Header(None, alias="X-Internal-API-Key"),
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_security),
) -> dict:
    """Router gate for endpoints reachable by BOTH humans and the node agent.

    #10198 gated the whole nodes/events/code-sync/roles routers behind the
    *human* service.management permission, which also 401'd the machine-to-
    machine agent-ingest endpoints (heartbeat/enroll/roles-definitions/code-sync
    -notify/events-sync) — the agent carries no user JWT, so heartbeats were
    rejected and the fleet Service table never populated (#11450).

    Machine callers presenting a valid ``AUTOBOT_INTERNAL_API_KEY`` bypass the
    user check; every other caller must be an authenticated user holding
    service.management — preserving #10198's human-surface gate. ``get_current_user``
    decides that person must be an admin (#20631), so the operator role is refused here too.
    """
    return await _internal_key_or_user(
        x_internal_api_key,
        credentials,
        lambda user: _permission_gate.enforce(request, user, (Permission.SERVICE_MANAGEMENT,)),
        request,
    )


async def get_current_user_or_registry_service(
    x_internal_api_key: str | None = Header(None, alias="X-Internal-API-Key"),
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_security),
    request: Request = None,
) -> dict:
    """Session gate for the few read/redeem routes the main backend's SLM client calls (#22144; #23533).

    Those are the VNC registry routes and the read-only role-owner and node-service listings.

    The internal service key authenticates that machine caller; every other caller goes through
    :func:`get_current_user` unchanged (admin session required). The general service JWT is NOT widened.
    """
    return await _internal_key_or_user(x_internal_api_key, credentials, request=request)


async def require_admin(current_user: dict = Depends(get_current_user)) -> dict:
    """FastAPI dependency requiring admin privileges (legacy binary check).

    For new endpoints prefer require_permission(Permission.ADMIN_SYSTEM).
    """
    if not current_user.get("admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return current_user


# Pre-built dependency for the service-management gate (#10198, epic #10193).
# Applied at router level to all SLM service-management routers so that an
# authenticated user WITHOUT service.management gets 403.  Reuses the shared
# ROLE_PERMISSIONS table — no second permission system.
require_service_management = require_permission(Permission.SERVICE_MANAGEMENT)


#: #20631: a valid key is refused when its owner is not an admin.
NON_ADMIN_KEY_DETAIL = "This API key's owner is not an administrator"


async def get_api_key_user(
    request: Request,
    x_api_key: str = Header(None, alias="X-API-Key"),
    db: AsyncSession = Depends(get_slm_db),
) -> dict:
    """FastAPI dependency to authenticate via API key.

    Args:
        x_api_key: API key from X-API-Key header
        db: Database session

    Returns:
        User payload dict (similar to JWT payload)

    Raises:
        HTTPException: If API key is invalid or missing
    """
    from user_management.services.api_key_service import APIKeyService
    from user_management.services.base_service import TenantContext

    if not x_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key required",
            headers={"WWW-Authenticate": "ApiKey"},
        )

    context = TenantContext(is_platform_admin=True)
    api_key_service = APIKeyService(db, context)

    api_key = await api_key_service.validate_key(x_api_key)
    if not api_key:
        await _reject_key(request, x_api_key, "Invalid or expired API key")

    user = await _get_user_for_api_key(db, api_key.user_id)
    if not user:
        await _reject_key(request, x_api_key, "User not found for API key", api_key_id=str(api_key.id))
    if not user.is_platform_admin:
        await _refuse_non_admin_key(request, x_api_key, str(api_key.id), user.username)

    # The KEY's authority, not the USER's (#16040).
    #
    # This returned `user.is_platform_admin` unconditionally, so a key created
    # with narrow scopes carried its owner's full authority -- platform admin
    # included -- while the UI that issued it displayed the narrow scopes. The
    # scope a person selected and the authority they granted were two different
    # things, and nothing in the console showed the difference.
    #
    # It has never been exploitable: this dependency has no callers, so no route
    # authenticates by API key through it. That is exactly why it is fixed now.
    # An unwired dependency and a wired one are indistinguishable from the
    # function body, and the first route to adopt this would have inherited the
    # defect silently rather than by anyone deciding to.
    #
    # `admin` is an AND: a key cannot exceed its owner's authority, and it cannot
    # exceed its own scopes either. `APIKey.has_scope` already implements exact,
    # wildcard and global-admin matching, so the check belongs there rather than
    # in a second copy here.
    #
    # `role` is the owner's, by the same rule a session gets. So the role half
    # of the #16040 AC2 intersection checks the owner, and the key half checks
    # the scopes. A key made before scopes were enforced keeps its owner's full
    # authority until its grace period ends (AC5), and must then be re-issued.
    deadline = await _legacy_grace_or_401(request, x_api_key, api_key)
    return {
        "sub": user.username,
        "role": role_for_user(user.is_platform_admin).value,
        "admin": user.is_platform_admin and api_key.has_scope("admin:*"),
        "scopes": list(api_key.scopes or []),
        "api_key_id": str(api_key.id),
        "legacy_full_scope": deadline is not None,
    }


async def _audit_or_503(request: Request, **row) -> None:
    """Write the key request's audit row (#16294), or answer 503: an unaudited key request never proceeds."""
    try:
        await audit_key_request(request, **row)
    except AuditUnavailable:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=AUDIT_UNAVAILABLE_DETAIL)


async def _reject_key(request: Request, presented: str, reason: str, api_key_id: str | None = None) -> NoReturn:
    """Audit a rejected key (#16294), then answer 401."""
    await _audit_or_503(
        request,
        action="api_key_rejected",
        allowed=False,
        status=401,
        presented_key=presented,
        api_key_id=api_key_id,
        reason=reason,
    )
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=reason, headers={"WWW-Authenticate": "ApiKey"})


async def _refuse_non_admin_key(request: Request, presented: str, api_key_id: str, username: str) -> NoReturn:
    """Audit a key whose owner is not an admin, then answer 403: the SLM is admin only (#20631)."""
    await _audit_or_503(
        request,
        action="api_key_refused_owner",
        allowed=False,
        status=403,
        presented_key=presented,
        api_key_id=api_key_id,
        username=username,
        reason=NON_ADMIN_KEY_DETAIL,
    )
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NON_ADMIN_KEY_DETAIL)


async def _legacy_grace_or_401(request: Request, presented: str, api_key):
    """Return a pre-enforcement key's grace deadline, or None for a scoped key (#16040 AC5).

    A key inside its grace period is warned about on every use. A key whose
    grace period has ended is refused with 401 until it is re-issued with
    explicit scopes.
    """
    deadline = legacy_grace_deadline(api_key.created_at)
    if deadline is None:
        return None
    if now_utc() >= deadline:
        await _reject_key(
            request,
            presented,
            "This API key predates scope enforcement and its grace period has ended; re-issue it",
            api_key_id=str(api_key.id),
        )
    logger.warning(
        "API key %s predates scope enforcement: it keeps its owner's full authority until %s; re-issue it",
        api_key.key_prefix,
        deadline.date().isoformat(),
    )
    return deadline


def require_key_permission(permission: Permission) -> Callable:
    """Like ``require_permission``, for a route that authenticates by API key (#16040 AC4).

    The key's authority is its owner's role intersected with its scope bundle, and only
    an admin's key gets that far (#20631, in ``get_api_key_user``).
    A key lacking the scope gets 403, not 401. Depending on this is what puts a
    route on the key allow-list (``services/api_key_routes.py``, #16294), which
    ships empty. Every decision is audited as a key request.
    """

    async def _check(request: Request, current_user: dict = Depends(get_api_key_user)) -> dict:
        allowed = await evaluate_permission(current_user, permission)
        await _audit_or_503(
            request,
            action="api_key_request" if allowed else "api_key_refused_scope",
            allowed=allowed,
            status=200 if allowed else 403,
            presented_key=request.headers.get("X-API-Key"),
            api_key_id=current_user.get("api_key_id"),
            username=current_user.get("sub"),
            permission=permission.value,
        )
        if not allowed:  # the key-request row above is this denial's audit record
            raise _permission_gate.forbidden((permission,))
        return current_user

    return mark_key_permission(_check, permission)


async def _get_user_for_api_key(db: AsyncSession, user_id):
    """The user a key belongs to, or None when there is none who may act (#20446).

    A key outlives its owner's standing: ``APIKey.is_valid`` judges the KEY (active, unexpired,
    unrevoked), never the person. An owner who is deactivated or soft-deleted gets no key
    authority, the same as one who does not exist, so the caller refuses all three alike.

    Args:
        db: Database session
        user_id: User UUID

    Returns:
        User instance, or None if absent, inactive or deleted
    """
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or login_refusal(user) is not None:
        return None
    return user
