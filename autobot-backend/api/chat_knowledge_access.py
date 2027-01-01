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
from typing import Any, Dict, Iterable, List, Tuple

from fastapi import HTTPException, Request

from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_principal_id
from autobot_shared.redis_client import get_redis_client
from autobot_shared.security.path_validator import validate_path
from chat_history.session_file import session_file_exists
from security.session_company import OtherCompanyRefusal
from security.session_owner_index import owned_session_ids
from security.session_ownership import SessionOwnershipValidator
from security.session_posture import authenticated_user, read_owner, validate_strict_hidden
from user_management.database import db_session_context
from user_management.services.user_service import UserService
from utils.chat_utils import get_chat_history_manager

logger = get_logger(__name__)

_ID_KEYS = ("chat_id", "session_id")
#: Route names (the handler's) whose chat id rules differ: a new chat, a file upload, and an optional chat.
_NEW_CHAT_ROUTE = "create_chat_context"
_UPLOAD_ROUTE = "upload_file_to_chat"
_OPTIONAL_CHAT_ROUTE = "search_chat_knowledge"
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


def _is_route(request: Request, name: str) -> bool:
    """Whether the matched route is the POST handler *name*; a URL suffix says nothing about that."""
    return request.method == "POST" and getattr(request.scope.get("route"), "name", None) == name


async def _body_fields(request: Request) -> Any:
    """The request body as the route will read it: form fields, else JSON, else nothing."""
    if request.headers.get("content-type", "").lower().startswith(_FORM_TYPES):
        return await request.form()
    if _is_route(request, _UPLOAD_ROUTE):
        return None  # a form route: anything else is refused by its own validation
    try:
        return await request.json()
    except ValueError:
        return None


async def require_chat_ids_access(request: Request) -> None:
    """Router dependency: every chat id the path, query or body names must pass ``require_chat_access``."""
    body = await _body_fields(request)
    sources = [request.path_params, request.query_params, body if hasattr(body, "get") else {}]
    named = {source.get(key) for source in sources for key in _ID_KEYS}
    ids = {value for value in named if isinstance(value, str)}
    if any(not value.strip() for value in ids) and not _is_route(request, _OPTIONAL_CHAT_ROUTE):
        raise HTTPException(status_code=400, detail="chat_id is required")
    must_exist = not _is_route(request, _NEW_CHAT_ROUTE)
    for chat_id in sorted(value for value in ids if value.strip()):
        decision = await require_chat_access(chat_id, request, must_exist=must_exist)
        request.state.chat_access = {**decision, "chat_id": chat_id}  # a request may name more than one chat


async def _stored_chat_ids(request: Request) -> List[str]:
    return [entry["chatId"] for entry in await get_chat_history_manager(request).list_session_ids()]


async def _owned_and_shared(current_user: Dict, request: Request) -> Tuple[set, set]:
    """The ids of the chats the caller owns, and of those shared with them, from the session stores."""
    validator = SessionOwnershipValidator(await get_redis_client(async_client=True, database="main"))
    username = current_user.get("username")
    owned: set = set()
    if username:
        history = get_chat_history_manager(request)
        stored = await _stored_chat_ids(request)
        owned = await owned_session_ids(validator, username, stored, history.get_session_owner)
    shared = await validator.get_shared_sessions(current_user.get("user_id", username))
    return owned, set(shared)


async def chats_of_caller(current_user: Dict, chat_ids: Iterable[str], request: Request) -> List[str]:
    """Those of *chat_ids* the caller owns or has shared with them: what a search naming no chat may read.

    Only the caller's own and shared chats are checked. The right of some callers to open any chat does not
    widen an unscoped search: for a chat not shared with the caller, the recorded owner is asked.
    """
    owned, shared = await _owned_and_shared(current_user, request)
    mine: List[str] = []
    for chat_id in [c for c in list(chat_ids) if c in owned or c in shared]:
        try:
            decision = await require_chat_access(chat_id, request)
            if chat_id not in shared and await read_owner(chat_id, request) != decision["user_data"].get("username"):
                continue
        except HTTPException as refused:
            if refused.status_code not in (403, 404):
                raise
            continue
        mine.append(chat_id)
    return mine


async def _principal_of(username: str) -> str:
    """The principal id of the account *username*; the name itself when there is no account record."""
    try:
        async with db_session_context() as session:
            user = await UserService(session).get_user_by_username(username)
    except Exception as exc:
        logger.error("Could not look up the chat owner's account (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Cannot resolve the chat owner") from exc
    return str(user.id) if user else username


async def context_owner_id(chat_id: str, current_user: Dict, request: Request) -> str | None:
    """Who a chat's context is filed for: the recorded chat owner, else the caller of a new chat.

    A stored chat with no recorded owner is filed for the administrator acting on it, so what is stored from it
    has an owner; for anyone else (a share) None leaves the context's owner as it is.
    """
    owner = await read_owner(chat_id, request)
    if owner and owner != current_user.get("username"):
        return await _principal_of(owner)
    if not owner and not is_admin_role(current_user.get("role")):
        if await session_file_exists(get_chat_history_manager(request), chat_id):
            return None
    return resolve_principal_id(current_user)


async def own_chat_file(
    storage_dir: str, associations: Dict[str, list], chat_id: str, file_path: str, request: Request
) -> str:
    """*file_path* resolved, when it is a file of *chat_id* in chat storage; otherwise a 400.

    Chat storage is one folder, and a chat's files in it carry its id as a prefix (``upload_file_to_chat``). One
    id can be the prefix of another, so a name that also carries a longer stored chat id is that chat's file.
    A path another chat already holds is refused too.
    """
    refused = HTTPException(status_code=400, detail="file_path must name a file of this chat")
    try:
        resolved = validate_path(file_path, allowed_roots=[storage_dir])
    except (ValueError, PermissionError):
        raise refused from None
    held = {a.file_path for other, items in associations.items() if other != chat_id for a in items}
    if resolved.parent != Path(storage_dir).resolve() or not resolved.name.startswith(f"{chat_id}_"):
        raise refused
    longer = [other for other in await _stored_chat_ids(request) if other.startswith(f"{chat_id}_")]
    if resolved.name.startswith(tuple(f"{other}_" for other in longer)):
        raise refused
    if str(resolved) in held or file_path in held:
        raise refused
    return str(resolved)
