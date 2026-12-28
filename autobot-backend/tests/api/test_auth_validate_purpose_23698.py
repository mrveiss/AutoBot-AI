# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""POST /api/auth/validate reports a token made for another purpose as not valid (#23698).

Every token here is signed with the key the endpoint accepts and verified by the real
``verify_jwt_token``, so only the claim check can refuse it.
"""

from datetime import timedelta
from functools import partial
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.auth import validate_token
from api.schemas_agent import AuthValidateRequest
from autobot_shared.auth.interactive_principal import LOGIN_TOKEN_TYPE
from autobot_shared.auth.jwt_core import encode_jwt

SIGNING_KEY = "k" * 40

OTHER_PURPOSE = {
    "run": {"aud": "autobot-run", "run_id": "run-1", "agent_id": "agent-1", "scope": []},
    "device": {"aud": "autobot-device", "device_id": "dev-1", "user_id": "u-1", "scope": "read"},
    "service": {"sub": "service:backend", "service": True},
    "mfa_pending": {"sub": "alice", "mfa_pending": True},
}
SESSION = {"username": "alice", "user_id": "u-1", "session_id": "s-1", "token_type": LOGIN_TOKEN_TYPE}


async def _validate(auth_middleware, claims: dict, lifetime: timedelta):
    mw = MagicMock()
    mw.jwt_secret = SIGNING_KEY
    mw.jwt_public_key = None
    mw.is_account_locked.return_value = False
    mw.get_session.return_value = {"user_data": {}}
    mw.verify_jwt_token = partial(auth_middleware.AuthenticationMiddleware.verify_jwt_token, mw)
    token = encode_jwt(claims, secret=SIGNING_KEY, expires_delta=lifetime)

    with (
        patch("api.auth.get_auth_middleware", return_value=mw),
        patch("api.auth.revoked_by_password_change_for_introspection", AsyncMock(return_value=False)),
    ):
        return await validate_token(request=MagicMock(), body=AuthValidateRequest(token=token), _=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(OTHER_PURPOSE))
@pytest.mark.parametrize("lifetime", [timedelta(hours=1), timedelta(minutes=-5)], ids=["current", "expired"])
async def test_a_token_for_another_purpose_is_not_valid(real_auth_middleware, kind, lifetime):
    result = await _validate(real_auth_middleware, OTHER_PURPOSE[kind], lifetime)

    assert result.valid is False
    assert result.claims is None


@pytest.mark.asyncio
async def test_a_session_token_is_still_valid(real_auth_middleware):
    result = await _validate(real_auth_middleware, SESSION, timedelta(hours=1))

    assert result.valid is True
    assert result.claims.username == "alice"
