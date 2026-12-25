# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Short-lived playback tickets: a media element sends no Authorization header (#23668).

A ticket names one user, one recording and this purpose only, and expires. It is signed with a key derived from
the session secret, so it is not a login token and cannot be used as one.
"""

import base64
import binascii
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from auth_middleware import get_auth_middleware
from autobot_shared.env_registry import env
from autobot_shared.security.constant_time import secure_compare

PURPOSE = "transcriber-media"


@dataclass(frozen=True)
class TicketHolder:
    user_id: str
    is_admin: bool


def _key() -> bytes:
    return hmac.new(get_auth_middleware().jwt_secret.encode("utf-8"), PURPOSE.encode("utf-8"), hashlib.sha256).digest()


def _signature(payload: str) -> str:
    return hmac.new(_key(), payload.encode("ascii"), hashlib.sha256).hexdigest()


def lifetime_seconds() -> int:
    return env("AUTOBOT_TRANSCRIBER_MEDIA_TICKET_SECONDS")


def issue(user_id: str, recording_id: int, *, is_admin: bool) -> str:
    claims = {"u": user_id, "a": is_admin, "r": recording_id, "p": PURPOSE, "e": time.time() + lifetime_seconds()}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).decode("ascii")
    return f"{payload}.{_signature(payload)}"


def read(ticket: str | None, recording_id: int) -> TicketHolder | None:
    """Who *ticket* was issued to; ``None`` when it is missing, forged, expired or for something else."""
    payload, _, signature = (ticket or "").partition(".")
    try:
        if not payload or not secure_compare(signature, _signature(payload)):
            return None
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (UnicodeError, binascii.Error, ValueError):
        return None
    if claims.get("p") != PURPOSE or claims.get("r") != recording_id or claims.get("e", 0) <= time.time():
        return None
    return TicketHolder(str(claims["u"]), claims.get("a") is True)
