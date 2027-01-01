# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What somebody who is not an administrator may do on the voice routes (#24385).

A cloned voice is somebody's voice. A non-administrator is offered, and may name, only the built-in voices and
the voices an administrator put on the active personality. Server speakers are an administrator's.
"""

from collections.abc import Callable

from fastapi import Depends, HTTPException, Request

from api.voice_failures import speech_failures
from auth_middleware import get_current_user
from autobot_shared.auth.permissions import ADMIN_ROLES, is_admin_role, role_value
from services.personality_service import get_personality_manager

#: The right of the role table that listing the voices takes.
SPEAK_RIGHT = "allow_voice_speak"
#: All a non-administrator is told about a voice: no consent record, no creation date.
_LISTED_FIELDS = ("id", "name", "builtin")


def _refuse_non_admin(request: Request, user: dict) -> None:
    """403, recorded as every administrator gate records its refusals."""
    from auth_rbac import audit_role_denied  # noqa: PLC0415  (auth_rbac imports the auth middleware)

    audit_role_denied(user, sorted(ADMIN_ROLES), role_value(user.get("role")).lower(), request)
    raise HTTPException(status_code=403, detail="Admin permission required for this operation")


async def require_voice_list(request: Request, current_user: dict = Depends(get_current_user)) -> dict:
    """The gate of ``GET /voices``: a signed-in user who may have speech, or the service the route names (#16333)."""
    if current_user.get("service"):
        return current_user
    if not request.app.state.security_layer.check_permission(role_value(current_user.get("role")), SPEAK_RIGHT):
        raise HTTPException(status_code=403, detail="Permission denied to list voices.")
    return current_user


def _personality_voices() -> set[str]:
    """The voices an administrator put on the active personality."""
    profile = get_personality_manager().get_active_profile()
    if not profile:
        return set()
    return {voice for voice in (profile.voice_id, *profile.voice_ids.values()) if voice}


def voices_for(user: dict, voices: list[dict]) -> list[dict]:
    """*voices* as *user* may see them: all of it for an administrator or the named service."""
    if user.get("service") or is_admin_role(user.get("role")):
        return voices
    chosen = _personality_voices()
    return [
        {field: voice[field] for field in _LISTED_FIELDS if field in voice}
        for voice in voices
        if voice.get("builtin") or voice.get("id") in chosen
    ]


async def require_offered_voice(request: Request, user: dict, voice_id: str, provider: Callable) -> None:
    """403 when a non-administrator names a voice that :func:`voices_for` would not offer them."""
    if not voice_id or is_admin_role(user.get("role")) or voice_id in _personality_voices():
        return
    with speech_failures():
        voices = await provider().list_voices()
    if not any(voice.get("id") == voice_id and voice.get("builtin") for voice in voices):
        _refuse_non_admin(request, user)


def require_admin_for_playback(request: Request, user: dict, play_locally: bool) -> None:
    """403 when a non-administrator asks for speech on the server's own speakers."""
    if play_locally and not is_admin_role(user.get("role")):
        _refuse_non_admin(request, user)
