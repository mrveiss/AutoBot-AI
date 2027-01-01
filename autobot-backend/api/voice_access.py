# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What somebody who is not an administrator may do on the voice routes (#24385).

A cloned voice is somebody's voice. A non-administrator is offered, and may name, only the built-in voices and
the voices an administrator put on the active personality. Server speakers are an administrator's.
"""

import asyncio
import time
from collections.abc import Callable
from weakref import WeakKeyDictionary

from fastapi import Depends, HTTPException, Request, WebSocket

from api.voice_failures import speech_failures
from auth_middleware import get_current_user
from autobot_shared.auth.permissions import ADMIN_ROLES, is_admin_role, role_value
from autobot_shared.env_utils import env_int_clamped
from services.personality_service import get_personality_manager

#: The right of the role table that listing the voices and the voice connection take.
SPEAK_RIGHT = "allow_voice_speak"
#: The right that transcribing and the live audio channel take.
LISTEN_RIGHT = "allow_voice_listen"
#: The code a named voice that is not offered is refused with; the page then uses the default voice.
VOICE_NOT_OFFERED_CODE = "voice.not_offered"
#: All a non-administrator is told about a voice: no consent record, no creation date.
_LISTED_FIELDS = ("id", "name", "builtin")
_ADMIN_REQUIRED = "Admin permission required for this operation"
#: How long the built-in voice ids of a speech service are kept before it is asked again.
BUILTIN_VOICES_TTL_SECONDS = env_int_clamped("AUTOBOT_VOICE_BUILTIN_IDS_TTL_SECONDS", 300, 1, 86_400)
#: Per speech service: (when to ask again, the ids). A failed listing is never stored.
_builtin_ids: WeakKeyDictionary = WeakKeyDictionary()


def _refuse_non_admin(request: Request, user: dict, detail: str | dict = _ADMIN_REQUIRED) -> None:
    """403, recorded as every administrator gate records its refusals."""
    from auth_rbac import audit_role_denied  # noqa: PLC0415  (auth_rbac imports the auth middleware)

    audit_role_denied(user, sorted(ADMIN_ROLES), role_value(user.get("role")).lower(), request)
    raise HTTPException(status_code=403, detail=detail)


def may_speak(security_layer, user: dict) -> bool:
    """Whether the role table gives *user* the speak right."""
    return security_layer.check_permission(role_value(user.get("role")), SPEAK_RIGHT)


def refused_connection(websocket: WebSocket, user: dict | None, right: str, audit_name: str) -> tuple[int, str] | None:
    """The close code and reason of a voice connection that is not taken; None for one that is."""
    if user is None:
        return 4001, "Authentication required"
    security_layer = websocket.app.state.security_layer
    if security_layer.check_permission(role_value(user.get("role")), right):
        return None
    security_layer.audit_log(audit_name, role_value(user.get("role")), "denied", {"reason": "permission_denied"})
    return 4003, "Voice permission required"


async def require_voice_list(request: Request, current_user: dict = Depends(get_current_user)) -> dict:
    """The gate of ``GET /voices``: a signed-in user who may have speech, or the service the route names (#16333)."""
    if current_user.get("service"):
        return current_user
    if not may_speak(request.app.state.security_layer, current_user):
        raise HTTPException(status_code=403, detail="Permission denied to list voices.")
    return current_user


async def require_speaker(request: Request, current_user: dict = Depends(get_current_user)) -> dict:
    """The gate of ``GET /limits``: a signed-in user who may have speech (#24405)."""
    if not may_speak(request.app.state.security_layer, current_user):
        raise HTTPException(status_code=403, detail="Permission denied to use speech.")
    return current_user


def _personality_voices() -> set[str]:
    """The voices an administrator put on the active personality; none when the personalities cannot be read."""
    profile = get_personality_manager().get_active_profile(require_index=True)
    if not profile:
        return set()
    return {voice for voice in (profile.voice_id, *profile.voice_ids.values()) if voice}


async def _builtin_voice_ids(service) -> frozenset:
    """The ids of *service*'s built-in voices, asked at most once per TTL."""
    kept = _builtin_ids.get(service)
    if kept and time.monotonic() < kept[0]:
        return kept[1]
    ids = frozenset(voice.get("id") for voice in await service.list_voices() if voice.get("builtin") is True)
    _builtin_ids[service] = (time.monotonic() + BUILTIN_VOICES_TTL_SECONDS, ids)
    return ids


async def voices_for(user: dict, voices: list[dict]) -> list[dict]:
    """*voices* as *user* may see them: all of it for an administrator or the named service."""
    if user.get("service") or is_admin_role(user.get("role")):
        return voices
    chosen = await asyncio.to_thread(_personality_voices)
    return [
        {field: voice[field] for field in _LISTED_FIELDS if field in voice}
        for voice in voices
        if voice.get("builtin") is True or voice.get("id") in chosen
    ]


class OfferedVoices:
    """Which voices *user* may name: the one rule of the routes and of the voice connection.

    The built-in ids are kept for a while; the active personality is read on every check, so a voice an
    administrator changes there counts for the next sentence.
    """

    def __init__(self, user: dict, provider: Callable) -> None:
        self._user = user
        self._provider = provider

    async def offers(self, voice_id: str) -> bool:
        """Whether *voice_id*, as the caller named it (empty: none named), may be used."""
        if not voice_id or is_admin_role(self._user.get("role")):
            return True
        if voice_id in await asyncio.to_thread(_personality_voices):
            return True
        return voice_id in await _builtin_voice_ids(self._provider())


async def require_offered_voice(request: Request, user: dict, voice_id: str, provider: Callable) -> None:
    """403 when a non-administrator names a voice that :func:`voices_for` would not offer them."""
    with speech_failures():
        offered = await OfferedVoices(user, provider).offers(voice_id)
    if not offered:
        detail = {"code": VOICE_NOT_OFFERED_CODE, "message": "That voice is not available"}
        _refuse_non_admin(request, user, detail)


def gate_server_playback(request: Request, user: dict, play_locally: bool) -> None:
    """403 when a non-administrator asks for speech on the server's own speakers."""
    if play_locally and not is_admin_role(user.get("role")):
        _refuse_non_admin(request, user)
