# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: an SLM permission covers one action, one body and one minute, and is no login."""

from datetime import datetime, timedelta, timezone

import pytest

from autobot_shared.auth import slm_action
from autobot_shared.auth.interactive_principal import is_login_token, is_purpose_bound
from autobot_shared.auth.jwt_core import decode_jwt, encode_jwt

_SECRET = "a-test-signing-secret-of-enough-length"  # pragma: allowlist secret
_BODY = b'{"choice":"local"}'


def _mint(**overrides):
    values = {"subject": "admin", "action": slm_action.SPEECH_CHOOSE, "body": _BODY, **overrides}
    return slm_action.mint_slm_action(_SECRET, **values)


def _refusal(token, secret=_SECRET, action=slm_action.SPEECH_CHOOSE, body=_BODY) -> str:
    with pytest.raises(slm_action.SlmActionRefused) as refused:
        slm_action.verify_slm_action(token, secret, action=action, body=body)
    return refused.value.reason


def test_it_verifies_for_its_own_action_and_body_and_names_the_person():
    claims = slm_action.verify_slm_action(_mint(), _SECRET, action=slm_action.SPEECH_CHOOSE, body=_BODY)

    assert claims["sub"] == "admin"


def test_another_body_or_action_is_refused():
    assert _refusal(_mint(), body=b'{"choice":"deepgram"}') == slm_action.PERMISSION_OTHER_REQUEST
    assert _refusal(_mint(), action=slm_action.SPEECH_MODEL_DOWNLOAD) == slm_action.PERMISSION_OTHER_REQUEST


def test_another_secret_is_refused():
    assert _refusal(_mint(), secret=_SECRET + "-other") == slm_action.PERMISSION_NOT_VALID


@pytest.mark.parametrize(
    ("age", "reason"), [(120, slm_action.PERMISSION_EXPIRED), (-120, slm_action.PERMISSION_NOT_VALID)]
)
def test_an_expired_permission_or_one_from_a_clock_far_ahead_is_refused(age, reason):
    issued = datetime.now(tz=timezone.utc) - timedelta(seconds=age)
    claims = decode_jwt(_mint(), secret=_SECRET)
    stale = encode_jwt({**claims, "iat": issued, "exp": issued + timedelta(seconds=60)}, secret=_SECRET)

    assert _refusal(stale) == reason


def test_a_longer_lifetime_than_allowed_is_refused():
    claims = decode_jwt(_mint(), secret=_SECRET)

    assert (
        _refusal(encode_jwt({**claims, "exp": claims["iat"] + 3600}, secret=_SECRET)) == slm_action.PERMISSION_NOT_VALID
    )


def test_a_session_token_is_not_a_permission_and_a_permission_is_not_a_login():
    session = encode_jwt({"sub": "admin", "admin": True}, secret=_SECRET, expiry_hours=1)
    claims = decode_jwt(_mint(), secret=_SECRET)

    assert _refusal(session) == slm_action.PERMISSION_NOT_VALID
    assert is_purpose_bound(claims) and not is_login_token(claims)
