# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may change the speech setup (#24187): the SLM's speech page, for a signed-in administrator.

A changing speech route takes one thing: the permission the SLM gives for that request
(``autobot_shared/auth/slm_action.py``). No login of any kind stands in for it, nor does authentication switched
off. The wake word's changing routes (#20976) take that permission or, as before it, an administrator's own
sign-in. A permission is taken once: its ``jti`` is written to Redis, and while that cannot be done nothing is admitted.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from fastapi import HTTPException, Request

from autobot_shared.auth import slm_action
from autobot_shared.auth.jwt_core import CLOCK_SKEW_LEEWAY_SECONDS
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from middleware.audit_actor import record_principal

logger = get_logger(__name__)

_SPENT_KEY = "autobot:slm_action:spent:{}"
_DETAILS = {
    slm_action.PERMISSION_EXPIRED: (
        "The SLM's permission had expired. Try again. If this persists, the clocks of the SLM and of AutoBot differ."
    ),
    slm_action.PERMISSION_NOT_VALID: (
        "The SLM's permission was not accepted. The SLM and AutoBot need the same signing secret, and the SLM's clock "
        f"may be at most {CLOCK_SKEW_LEEWAY_SECONDS} seconds ahead."
    ),
    slm_action.PERMISSION_OTHER_REQUEST: "The SLM's permission is for another request",
}
NO_SIGNING_KEY_DETAIL = "AutoBot has no signing secret to check the SLM's permission with"
NO_STORE_DETAIL = "The SLM's permission cannot be checked while Redis cannot be reached"
USED_DETAIL = "The SLM's permission was already used"
SLM_PAGE_ONLY_DETAIL = "Changes to speech settings are accepted only from the SLM page of a signed-in administrator"


def _shared_secret() -> str | None:
    """The secret the backend and the SLM share: the one the backend's tokens for the SLM are signed with."""
    from services.slm_client import _get_slm_signing_secret  # noqa: PLC0415  (heavy at import time)

    return _get_slm_signing_secret()


async def _spend(jti: str) -> None:
    """Record *jti* as used; refused when it already is, or when that cannot be recorded."""
    lifetime = slm_action.SLM_ACTION_LIFETIME_SECONDS + CLOCK_SKEW_LEEWAY_SECONDS + 1
    try:
        client = await get_async_redis_client(database="main")
        if client is None:
            raise ConnectionError("no Redis client")
        first = await client.set(_SPENT_KEY.format(jti), "1", nx=True, ex=lifetime)
    except Exception as exc:
        logger.error("An SLM permission could not be checked: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=NO_STORE_DETAIL) from exc
    if not first:
        raise HTTPException(status_code=403, detail=USED_DETAIL)


async def _from_slm(request: Request, token: str, action: str) -> dict[str, Any]:
    secret = _shared_secret()
    if not secret:
        raise HTTPException(status_code=503, detail=NO_SIGNING_KEY_DETAIL)
    try:
        claims = slm_action.verify_slm_action(token, secret, action=action, body=await request.body())
    except slm_action.SlmActionRefused as exc:
        logger.warning("Refused an SLM permission for %s: %s", action, exc.reason)
        raise HTTPException(status_code=403, detail=_DETAILS[exc.reason]) from exc
    await _spend(str(claims["jti"]))
    person = f"slm:{claims['sub']}"
    principal = {"username": person, "user_id": person, "auth_method": "slm_action"}
    record_principal(request, principal)  # the audit entry names the person
    return principal


def speech_change_gate(action: str) -> Callable[[Request], Awaitable[dict[str, Any]]]:
    """The dependency of a changing route: the SLM's permission for *action*, and nothing else."""

    async def gate(request: Request) -> dict[str, Any]:
        if token := request.headers.get(slm_action.SLM_ACTION_HEADER):
            return await _from_slm(request, token, action)
        raise HTTPException(status_code=403, detail=SLM_PAGE_ONLY_DETAIL)

    gate.slm_action = action  # read by the test that walks the routers
    return gate


def slm_or_admin_change_gate(action_of: Callable[[Request], str]) -> Callable[[Request], Awaitable[None]]:
    """A changing route the SLM's page and an administrator's own sign-in both reach (#20976).

    *action_of* names the action from the request, so that a value held in the path is part of what is permitted.
    A request that carries a permission is judged by it alone.
    """

    async def gate(request: Request) -> None:
        import auth_middleware  # noqa: PLC0415  (late-bound, so a test can patch the check)

        if token := request.headers.get(slm_action.SLM_ACTION_HEADER):
            await _from_slm(request, token, action_of(request))
        else:
            await auth_middleware.check_admin_permission(request)

    return gate
