# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat id that arrives in a turn's request body is checked before the turn uses it (#14010).

The routes that name the chat in their path check it with a dependency. The turn routes that take it in the body
call this first, with the same validator, before the message is scanned, stored or answered.
"""

from fastapi import Request

from chat_history.session_file import chat_is_stored
from security.session_ownership import build_owner_metadata
from utils.chat_utils import get_chat_history_manager, validate_chat_session_id

#: The validator's answers under which a chat that is not stored yet is the caller's new chat. A share, an
#: organisation admin or a violation let through by ``log_only`` does not make the caller its owner.
_CREATOR_REASONS = frozenset({"legacy_migration", "owner_match", "enforcement_disabled", "auth_disabled"})


async def _record_creator(manager, session_id: str, ownership: dict) -> None:
    """Write the durable owner of a new chat, as ``POST /chat/sessions`` does; a stored chat is left as it is."""
    if ownership.get("reason") not in _CREATOR_REASONS or await chat_is_stored(manager, session_id):
        return
    if owner := build_owner_metadata(ownership.get("user_data")):
        await manager.save_session(session_id, messages=[], append=True, metadata=owner)


async def check_turn_session(session_id: str | None, request: Request) -> None:
    """Refuse a chat the caller may not use, and record who a new one belongs to.

    A missing or badly formed id is left to the route, which answers it as it always has.
    """
    from api import chat as chat_api  # the one check lives there, and tests patch it there

    if not session_id or not validate_chat_session_id(session_id):
        return
    ownership = await chat_api.validate_chat_ownership(session_id, request)
    await _record_creator(get_chat_history_manager(request), session_id, ownership)
