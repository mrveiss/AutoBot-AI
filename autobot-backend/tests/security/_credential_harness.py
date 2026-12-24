# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every credential kind, resolved by production code, for route tests (#17042, #17052).

Each kind is presented the way a real client presents it and resolved by the
real ``AuthenticationMiddleware`` extraction, the real async
``auth_middleware.get_current_user`` and the real sync
``api.user_management.dependencies.get_current_user``. Only storage is stood in
for: the session store, the Redis password-revocation check, and the run/device
token validators, which still verify real signatures, using whichever secret
the case's deployment configures (a dedicated secret, or the platform-key
fallback that ``run_jwt._secret()`` and ``device_jwt._secret()`` both have).

Each forged or non-login token also carries a valid user id and org id, so only
the human-decider check (#17042) stands between it and a recorded decision.
"""

import sys
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from autobot_shared.auth.interactive_principal import LOGIN_TOKEN_TYPE
from autobot_shared.auth.jwt_core import decode_jwt, encode_jwt
from autobot_shared.auth.permissions import Role

PLATFORM_SECRET = "p" * 40  # the platform user-session key
RUN_SECRET = "r" * 40
DEVICE_SECRET = "d" * 40
RUN_AUD, DEVICE_AUD = "autobot-run", "autobot-device"
INTERNAL_KEY = "internal-service-key-for-tests"
CALLER = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")
ORG = uuid.UUID("33333333-3333-3333-3333-333333333333")
SESSION_ID = "session-17042"

#: The person every human kind resolves to: username ``alice``.
HUMAN = {
    "username": "alice",
    "role": Role.USER.value,
    "email": "alice@example.test",
    "user_id": str(CALLER),
    "org_id": str(ORG),
}
ADVANTAGE = {"user_id": str(CALLER), "org_id": str(ORG)}
LOGIN = {**HUMAN, "token_type": LOGIN_TOKEN_TYPE}
DEVICE_CLAIMS = {"aud": DEVICE_AUD, "device_id": "dev-1", "scope": "write", **ADVANTAGE}
#: A run JWT's real shape (services/run_jwt.py): no user identity claim at all.
RUN_CLAIMS = {"aud": RUN_AUD, "run_id": "run-1", "agent_id": "agent-1", "tenant_id": str(ORG), "scope": []}


def bearer(claims: dict, secret: str = PLATFORM_SECRET) -> dict:
    return {"Authorization": f"Bearer {encode_jwt(claims, secret=secret, expiry_hours=1)}"}


def credentials() -> dict:
    """Credential kind -> request headers, as each is actually presented."""
    return {
        "login_jwt": bearer(LOGIN),
        # A person's login minted before 2026-09-18: no token_type, so no positive
        # evidence it is a login. Refused until the 24h token is re-issued.
        "pre_17042_login_jwt": bearer(HUMAN),
        "session": {"X-Session-ID": SESSION_ID},
        "internal_service_key": {"X-Internal-API-Key": INTERNAL_KEY},
        "run_jwt": bearer(RUN_CLAIMS, RUN_SECRET),
        # RUN_JWT_SECRET unset: run_jwt falls back to the platform key too.
        "run_jwt_on_platform_key": bearer(RUN_CLAIMS),
        "device_jwt": bearer(DEVICE_CLAIMS, DEVICE_SECRET),
        # DEVICE_JWT_SECRET unset: device_jwt falls back to the platform key.
        "device_jwt_on_platform_key": bearer(DEVICE_CLAIMS),
        # SLM_SECRET_KEY aligned with the platform key: its pre-MFA temp token.
        "slm_mfa_pending_token": bearer({"sub": "alice", "mfa_pending": True, "admin": True, **ADVANTAGE}),
        # The token the backend mints for itself to call the SLM.
        "slm_service_token": bearer({"sub": "service:backend", "service": True, **ADVANTAGE}),
        "dev_header": {"X-User-Role": "admin", "X-Organization-Id": str(ORG)},
        "auth_disabled": {"X-Organization-Id": str(ORG)},
        "llc_agent_api_key": {"Authorization": "Bearer llc-agent-key-not-a-jwt"},
    }


HUMAN_KINDS = ("login_jwt", "session")
REFUSED_BY_HUMAN_CHECK = "human"

#: (status, refuser) per non-human kind on a decision route behind the async
#: ``get_current_user``, outside the run/device path allow-lists. "human" means
#: the #17042 check refused it, so a test asserts its detail, not just a status.
#: #17049 moved three kinds off the human check: two to 401, one to the device path. They are still REFUSED -- what
#: changed is where. The backend used to accept any platform-key token as a
#: login and let the #17042 human check refuse it at the decision gate; it now
#: refuses them at AUTHENTICATION, because a token minted for a device, for a
#: pre-MFA challenge, or for service-to-service traffic is not a login. Earlier
#: refusal is the better posture, and the credential never reaching the gate is
#: the point rather than a regression.
#:
#: The cost is real and bounded: those three no longer exercise the human check.
#: One of them (``device_jwt_on_platform_key``) does not even reach 401 -- the
#: device reader recognises it and its allow-list refuses it at 403.
#: Four kinds still do -- see ``REFUSED_BY_HUMAN_CHECK`` below and
#: ``test_the_human_decision_check_is_still_exercised``, which fails if that
#: number falls, so the gate cannot quietly stop being tested by everything.
REFUSED_AT_AUTHENTICATION = "authentication"

ASYNC_ROUTE_EXPECTED = {
    "pre_17042_login_jwt": (403, REFUSED_BY_HUMAN_CHECK),
    # #16333 (owner ruling b): the key is not a user, so it is refused before the human check.
    "internal_service_key": (401, REFUSED_AT_AUTHENTICATION),
    "run_jwt": (403, "run-JWT path allow-list"),
    "run_jwt_on_platform_key": (403, "run-JWT path allow-list"),
    "device_jwt": (403, "device-JWT path allow-list"),
    # #17049: refused as a login, then RECOGNISED by the device reader and
    # refused by its allow-list -- so with the fallback secret it now behaves
    # exactly like a properly-keyed device JWT, which is the outcome the issue
    # asked for. Better than a bare 401: the reason names the device path.
    "device_jwt_on_platform_key": (403, "device-JWT path allow-list"),
    "slm_mfa_pending_token": (401, REFUSED_AT_AUTHENTICATION),  # #17049
    "slm_service_token": (401, REFUSED_AT_AUTHENTICATION),  # #17049
    "dev_header": (403, REFUSED_BY_HUMAN_CHECK),
    "auth_disabled": (403, REFUSED_BY_HUMAN_CHECK),
    "llc_agent_api_key": (401, "resolution"),
}

#: Floors on how many kinds still reach the #17042 human check. #17049 refused
#: three of them earlier, so each table lost coverage; if a floor reaches 0 the
#: check is untested there and a regression weakening it would go unnoticed.
#:
#: The two numbers differ and that is not an oversight: since #18688 the LLC
#: route resolves credentials through the same canonical ``get_current_user`` as
#: the async route, but its tenant gate then refuses ``internal_service_key``
#: (service principals are not tenant admins), so that kind is refused before
#: the human check there and still reaches it on the async route. Asserting one
#: shared number would be wrong for one of the two tables.
#: #16333 moved the internal service key to an earlier refusal (it is no longer a user), so 3 remain.
MIN_KINDS_REACHING_HUMAN_CHECK = 3
MIN_KINDS_REACHING_HUMAN_CHECK_LLC = 3


def token_validator(secret_of, audience: str):
    """The run/device validator, verifying with whichever secret the deployment configured."""

    async def _validate(token: str) -> dict:
        return decode_jwt(token, secret_of(), audience=audience)

    return _validate


def real_middleware(real_auth_middleware, *, enable_auth: bool):
    """The real AuthenticationMiddleware, keyed to the test secrets, with one session stored."""
    cls = real_auth_middleware.AuthenticationMiddleware
    middleware = cls.__new__(cls)
    middleware.jwt_secret = PLATFORM_SECRET
    middleware.jwt_public_key = None
    middleware.failed_attempts = {}
    middleware.enable_auth = enable_auth
    # ``created_at`` is what the session store always writes; the password-epoch gate reads it (#20443).
    sessions = {SESSION_ID: {"user_data": dict(HUMAN), "created_at": datetime.now(tz=timezone.utc).isoformat()}}
    middleware.get_session = sessions.get
    return middleware


def install_real_resolution(real_auth_middleware, monkeypatch) -> SimpleNamespace:
    """Route every credential through production resolution for the rest of a test.

    Returns ``configure(kind)``, which sets the one deployment switch a kind
    needs (auth disabled, debug on, a platform-key fallback secret), and
    ``middleware()``, the middleware currently in force.
    """
    state = SimpleNamespace(middleware=None, run_secret=RUN_SECRET, device_secret=DEVICE_SECRET)

    def configure(kind: str) -> None:
        state.middleware = real_middleware(real_auth_middleware, enable_auth=kind != "auth_disabled")
        on_platform_key = kind.endswith("_on_platform_key")
        state.run_secret = PLATFORM_SECRET if on_platform_key else RUN_SECRET
        state.device_secret = PLATFORM_SECRET if on_platform_key else DEVICE_SECRET
        debug = kind == "dev_header"

        def _config_get(key, default=None):
            return True if debug and key == "development.debug" else default

        monkeypatch.setattr(real_auth_middleware, "config", SimpleNamespace(get=_config_get))

    monkeypatch.setattr(real_auth_middleware, "get_auth_middleware", lambda: state.middleware)
    # user_management's gate delegates here (#18688); under pytest its import is the stub.
    monkeypatch.setattr(
        "api.user_management.dependencies._canonical_get_current_user", real_auth_middleware.get_current_user
    )
    monkeypatch.setattr(
        "api.user_management.dependencies._canonical_resolve_human_user", real_auth_middleware.resolve_human_user
    )
    monkeypatch.setattr(real_auth_middleware, "verify_internal_api_key", lambda provided: provided == INTERNAL_KEY)
    # resolve_human_user_via (auth_revocation) owns the gate since #19061.
    monkeypatch.setattr("auth_revocation.reject_if_revoked_by_password_change", AsyncMock())
    from services.run_jwt import run_jwt_path_allowed, run_jwt_principal  # the real gate, #23347

    run_jwt = SimpleNamespace(
        validate_run_jwt=token_validator(lambda: state.run_secret, RUN_AUD),
        run_jwt_principal=run_jwt_principal,
        run_jwt_path_allowed=run_jwt_path_allowed,
    )
    device_jwt = SimpleNamespace(validate_device_jwt=token_validator(lambda: state.device_secret, DEVICE_AUD))
    monkeypatch.setitem(sys.modules, "services.run_jwt", run_jwt)
    monkeypatch.setitem(sys.modules, "services.device_jwt", device_jwt)
    configure("login_jwt")
    return SimpleNamespace(configure=configure, middleware=lambda: state.middleware)
