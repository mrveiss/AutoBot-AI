# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chat route with ``session_id`` in its body does before it reads or stores anything (#24482)."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import Request

from api.chat_turn_access import record_new_chat_owner, require_storable_chat_id
from chat_command_gate import is_known_command


async def admitted_content(
    message: Any,
    request: Request,
    scan: Callable[[str, str], str],
    check_provider: Callable[[str | None, str], None] | None = None,
) -> str:
    """The message's content for a caller who may write to its chat, through *scan*; 422 when its id can name none.

    The owner is written last, when nothing is left that refuses the message, and before the turn stores it. A command
    AutoBot has is returned as typed and writes nothing: the shared turn refuses it, so it reaches no model, and the
    scan would answer for it first. So does an empty message, which the route refuses.
    """
    from api import chat as chat_api  # the one ownership check lives there, and tests patch it there

    require_storable_chat_id(message.session_id)
    ownership = await chat_api.validate_chat_ownership(message.session_id, request)
    if is_known_command(message.content) or not message.content.strip():
        return message.content
    content = scan(message.content, message.session_id)
    if check_provider:
        check_provider(message.provider, message.session_id)
    await record_new_chat_owner(message.session_id, request, ownership)
    return content
