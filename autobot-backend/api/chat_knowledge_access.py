# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may use a chat's knowledge: the chat-knowledge routes' one ownership check (#17722, #19581).

The check is the canonical session-ownership validator in its STRICT posture (``validate_strict_hidden``), so no
enforcement flag relaxes it and another user's chat answers as an unknown id does. A person the chat is shared
with keeps access, decided by the validator's own share check.

``require_chat_ids_access`` runs on the whole router and reads ``chat_id`` / ``session_id`` wherever a request
names them, so a route added later is checked without asking for it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, List

from fastapi import HTTPException, Request

from autobot_shared.redis_client import get_redis_client
from autobot_shared.security.path_validator import validate_path
from security.session_company import OtherCompanyRefusal
from security.session_ownership import SessionOwnershipValidator
from security.session_posture import authenticated_user, read_owner, validate_strict_hidden

_ID_KEYS = ("chat_id", "session_id")
#: The one route that may name a chat that is not stored yet; an id that is stored still needs its owner.
_NEW_CHAT_ROUTE = "/context/create"
_FORM_TYPES = ("multipart/form-data", "application/x-www-form-urlencoded")


async def _share_grant(chat_id: str, request: Request) -> Dict[str, Any] | None:
    """The validator's decision for a person the chat is shared with, else None."""
    try:
        user = await authenticated_user(chat_id, request)
    except OtherCompanyRefusal:
        return None
    validator = SessionOwnershipValidator(await get_redis_client(async_client=True, database="main"))
    if not await validator.is_shared_with_user(chat_id, user.get("user_id", user.get("username"))):
        return None
    return {"authorized": True, "user_data": user, "reason": "shared_access"}


async def require_chat_access(chat_id: str, request: Request, *, must_exist: bool = True) -> Dict[str, Any]:
    """The caller owns *chat_id*, is an admin, or has it shared with them; otherwise the validator's refusal."""
    try:
        return await validate_strict_hidden(chat_id, request, must_exist=must_exist)
    except HTTPException as refused:
        if refused.status_code != 404 or not (shared := await _share_grant(chat_id, request)):
            raise
        return shared


async def _body_fields(request: Request) -> Any:
    """The request body as the route will read it: form fields, else JSON, else nothing."""
    if request.headers.get("content-type", "").startswith(_FORM_TYPES):
        return await request.form()
    try:
        return await request.json()
    except ValueError:
        return None


async def require_chat_ids_access(request: Request) -> None:
    """Router dependency: every chat id the path, query or body names must pass ``require_chat_access``."""
    body = await _body_fields(request)
    sources = [request.path_params, request.query_params, body if hasattr(body, "get") else {}]
    named = {source.get(key) for source in sources for key in _ID_KEYS}
    must_exist = not request.url.path.endswith(_NEW_CHAT_ROUTE)
    for chat_id in sorted(value for value in named if isinstance(value, str) and value):
        request.state.chat_access = await require_chat_access(chat_id, request, must_exist=must_exist)


async def chats_of_caller(chat_ids: Iterable[str], request: Request) -> List[str]:
    """Those of *chat_ids* the caller owns or has shared with them: what a search naming no chat may read.

    An admin's right to open any chat does not widen an unscoped search: the recorded owner is asked.
    """
    mine: List[str] = []
    for chat_id in list(chat_ids):
        try:
            decision = await require_chat_access(chat_id, request)
            username = decision["user_data"].get("username")
            if decision["reason"] == "admin" and await read_owner(chat_id, request) != username:
                continue
        except HTTPException as refused:
            if refused.status_code not in (403, 404):
                raise
            continue
        mine.append(chat_id)
    return mine


def own_chat_file(storage_dir: str, associations: Dict[str, list], chat_id: str, file_path: str) -> str:
    """*file_path* resolved, when it is a file of *chat_id* in chat storage; otherwise a 400.

    Chat storage is one folder, and a chat's files in it carry its id as a prefix (``upload_file_to_chat``). A path
    another chat already holds is refused too, since one id can be the prefix of another.
    """
    refused = HTTPException(status_code=400, detail="file_path must name a file of this chat")
    try:
        resolved = validate_path(file_path, allowed_roots=[storage_dir])
    except (ValueError, PermissionError):
        raise refused from None
    held = {a.file_path for other, items in associations.items() if other != chat_id for a in items}
    if resolved.parent != Path(storage_dir).resolve() or not resolved.name.startswith(f"{chat_id}_"):
        raise refused
    if str(resolved) in held or file_path in held:
        raise refused
    return str(resolved)
