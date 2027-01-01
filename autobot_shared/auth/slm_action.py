# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A short, single-use permission the SLM gives for one change on the backend (#24187).

The SLM mints it for a live administrator session, for one action and one request body. The backend verifies it;
the backend takes it for that request only. It is signed with the signing secret the SLM and the backend
already share, and its ``token_type`` keeps it from being read as a login anywhere (#17049). Whether it was used
before is the verifier's to check: see ``jti``.

``iat`` may be ahead of the verifier's clock by ``AUTOBOT_JWT_CLOCK_SKEW_LEEWAY_SECONDS`` (default 5) and no
more; a verifier whose clock is ahead has that much less of the lifetime, and at the lifetime none.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from autobot_shared.auth.jwt_core import JWTDecodeError, JWTExpiredError, decode_jwt, encode_jwt
from autobot_shared.security.constant_time import secure_compare

SLM_ACTION_HEADER = "X-SLM-Admin-Action"
SLM_ACTION_TOKEN_TYPE = "slm_admin_action"  # nosec B105  # a JWT token_type label, not a credential
SLM_ACTION_LIFETIME_SECONDS = 60

#: The actions a permission can name. One per changing request.
SPEECH_CHOOSE = "speech-setup.choose"
SPEECH_MODEL_DOWNLOAD = "speech-models.download"
SPEECH_MODEL_STOP = "speech-models.stop"
SPEECH_MODEL_REMOVE = "speech-models.remove"
WAKE_WORD_ADD = "wake-word.add"
WAKE_WORD_REMOVE = "wake-word.remove"
WAKE_WORD_CONFIG = "wake-word.config"
WAKE_WORD_ENABLE = "wake-word.enable"
WAKE_WORD_DISABLE = "wake-word.disable"

#: Why a permission is refused.
PERMISSION_EXPIRED = "expired"
PERMISSION_NOT_VALID = "not_valid"
PERMISSION_OTHER_REQUEST = "other_request"


class SlmActionRefused(Exception):
    """The permission does not cover this request; ``reason`` says which of the three."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def wake_word_removal(wake_word: str) -> str:
    """The action of removing one wake word (#20976): the word is in the path, not in the body."""
    return f"{WAKE_WORD_REMOVE}:{wake_word}"


def _body_sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def mint_slm_action(secret: str, *, subject: str, action: str, body: bytes) -> str:
    """A permission for *subject* to do *action* with exactly *body*, valid once and for a minute."""
    now = datetime.now(tz=timezone.utc)
    claims = {
        "token_type": SLM_ACTION_TOKEN_TYPE,
        "sub": subject,
        "act": action,
        "body_sha256": _body_sha256(body),
        "jti": secrets.token_urlsafe(16),
        "iat": now,
        "exp": now + timedelta(seconds=SLM_ACTION_LIFETIME_SECONDS),
    }
    return encode_jwt(claims, secret=secret)


def verify_slm_action(token: str, secret: str, *, action: str, body: bytes) -> dict[str, Any]:
    """The claims of *token* when it is a current permission for this action and body, else it raises."""
    try:
        claims = decode_jwt(token, secret=secret)
    except JWTExpiredError as exc:
        raise SlmActionRefused(PERMISSION_EXPIRED) from exc
    except JWTDecodeError as exc:
        raise SlmActionRefused(PERMISSION_NOT_VALID) from exc
    issued, expires = claims.get("iat"), claims.get("exp")
    if claims.get("token_type") != SLM_ACTION_TOKEN_TYPE or not (claims.get("sub") and claims.get("jti")):
        raise SlmActionRefused(PERMISSION_NOT_VALID)
    if not (isinstance(issued, (int, float)) and isinstance(expires, (int, float))):
        raise SlmActionRefused(PERMISSION_NOT_VALID)
    if expires - issued > SLM_ACTION_LIFETIME_SECONDS:
        raise SlmActionRefused(PERMISSION_NOT_VALID)
    named = secure_compare(str(claims.get("body_sha256", "")), _body_sha256(body))
    if claims.get("act") != action or not named:
        raise SlmActionRefused(PERMISSION_OTHER_REQUEST)
    return claims
