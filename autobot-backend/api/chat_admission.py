# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chat route with ``session_id`` in its body does before it reads or stores anything (#24482)."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import HTTPException, Request

from chat_command_gate import is_known_command
from chat_history.file_io import SESSION_FILE_LOCK_SUFFIX
from chat_history.session_file import chat_is_stored
from security.session_ownership import build_owner_metadata, validate_session_ownership
from utils.chat_utils import get_chat_history_manager, validate_chat_session_id

#: The longest file name, in bytes, the filesystems AutoBot keeps chats on take.
_FILE_NAME_MAX = 255


async def durable_owner_metadata(chat_history_manager, session_id: str, ownership: "dict | None") -> dict | None:
    """Owner metadata to write when the save path creates a session (#14020).

    `save_session` writes a `metadata` key only when one is passed, so saving to a
    session id with no existing file produced a session with **no durable owner**.
    Since #14018 made the file record authoritative, such a session reads as
    unowned every time its Redis key lapses and is claimed by whoever visits next.

    The write **mirrors the validator's own decision** rather than making an
    independent one. `validate_chat_ownership` returns ``legacy_migration`` exactly
    when it found no owner and granted the caller ownership — that is the only case
    where stamping the file is recording what already happened.

    It deliberately does NOT write on ``enforcement_disabled`` or ``auth_disabled``:
    those fast paths authorise **without checking any owner at all** (and disabled
    is the default today, #14010), so claiming there would let any authenticated
    caller permanently stamp themselves onto an ownerless session — a claim that
    would outlive the switch to enforced.
    """
    if not isinstance(ownership, dict) or ownership.get("reason") != "legacy_migration":
        return None
    return build_owner_metadata(ownership.get("user_data")) or None


def _require_storable(session_id: str) -> None:
    """422 for a chat id no chat file can be named by: empty, not an id, or too long with its lock file's suffix."""
    longest = f"{session_id}_chat.json{SESSION_FILE_LOCK_SUFFIX}"
    if not validate_chat_session_id(session_id) or len(longest.encode("utf-8")) > _FILE_NAME_MAX:
        raise HTTPException(status_code=422, detail="Invalid session ID format")


async def _has_file(manager: Any, session_id: str) -> bool:
    """Whether the chat is stored, in either file format; an id that leaves the directory names no chat."""
    try:
        return await chat_is_stored(manager, session_id)
    except ValueError:
        return False


async def keep_owner(session_id: str, request: Request, ownership: "dict | None") -> None:
    """Write the caller into a chat that is about to get its file, so that ownership does not end with the cache.

    For a claim the check has just made (``legacy_migration``), and for a caller the cache alone names as owner
    (``owner_match``): another route, or a request that stored nothing, made that claim. A chat that already has a
    file is left as it is: an ownerless one is not given to whoever asks first.
    """
    metadata = await durable_owner_metadata(None, session_id, ownership)
    if not metadata and isinstance(ownership, dict) and ownership.get("reason") == "owner_match":
        metadata = build_owner_metadata(ownership.get("user_data"))
    if not metadata:
        return
    manager = get_chat_history_manager(request)
    if not manager or await _has_file(manager, session_id):
        return
    _require_storable(session_id)  # only for a new file: an older chat may have a name we would not give today
    await manager.save_session(session_id, metadata=metadata, append=True)


async def require_own_chat(message: Any, request: Request) -> dict:
    """The ownership check of ``/chats/{id}/message``, for the chat the body names; 422 when it can name none."""
    _require_storable(message.session_id)
    return await validate_session_ownership(session_id=message.session_id, request=request)


async def admitted_content(
    message: Any,
    request: Request,
    scan: Callable[[str, str], str],
    check_provider: Callable[[str | None, str], None] | None = None,
) -> str:
    """The message's content for a caller who may write to its chat, through *scan*.

    The owner is written last, when nothing is left that refuses the message, and before the turn stores it. A command
    AutoBot has is returned as typed and writes nothing: the shared turn refuses it, so it reaches no model, and the
    scan would answer for it first. So does an empty message, which the route refuses.
    """
    ownership = await require_own_chat(message, request)
    if is_known_command(message.content) or not message.content.strip():
        return message.content
    content = scan(message.content, message.session_id)
    if check_provider:
        check_provider(message.provider, message.session_id)
    await keep_owner(message.session_id, request, ownership)
    return content
