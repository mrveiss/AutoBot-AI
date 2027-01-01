# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chat route with ``session_id`` in its body does before it reads or stores anything (#24482)."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import HTTPException, Request

from chat_command_gate import is_known_command
from chat_history.session_file import chat_is_stored
from security.session_ownership import build_owner_metadata, validate_session_ownership
from utils.chat_utils import get_chat_history_manager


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


async def keep_owner(session_id: str, request: Request, ownership: "dict | None") -> None:
    """Write the owner of a chat the check has just claimed into its file, as ``/chats/{id}/save`` does.

    The claim itself is a cache entry that expires. A chat that already has a file is left as it is: an ownerless one
    is not given to whoever asks first.
    """
    metadata = await durable_owner_metadata(None, session_id, ownership)
    if not metadata:
        return
    manager = get_chat_history_manager(request)
    if not await chat_is_stored(manager, session_id):
        await manager.save_session(session_id, metadata=metadata, append=True)


async def require_own_chat(message: Any, request: Request) -> None:
    """The ownership check of ``/chats/{id}/message``, for the chat the body names; 422 when it names none."""
    if not message.session_id:
        raise HTTPException(status_code=422, detail="Invalid session ID format")
    ownership = await validate_session_ownership(session_id=message.session_id, request=request)
    await keep_owner(message.session_id, request, ownership)


async def admitted_content(message: Any, request: Request, scan: Callable[[str, str], str]) -> str:
    """The message's content for a caller who may write to its chat, through *scan*.

    A command AutoBot has is returned as typed: the shared turn refuses it, so it reaches no model, and the scan
    would answer for it first.
    """
    await require_own_chat(message, request)
    return message.content if is_known_command(message.content) else scan(message.content, message.session_id)
