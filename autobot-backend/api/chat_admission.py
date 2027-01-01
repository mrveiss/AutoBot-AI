# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chat route with ``session_id`` in its body does before it reads or stores anything (#24482)."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import Request

from chat_command_gate import is_known_command
from security.session_ownership import validate_session_ownership


async def require_own_chat(message: Any, request: Request) -> None:
    """The ownership check of ``/chats/{id}/message``, for the chat the body names."""
    if message.session_id:
        await validate_session_ownership(session_id=message.session_id, request=request)


async def admitted_content(message: Any, request: Request, scan: Callable[[str, str], str]) -> str:
    """The message's content for a caller who may write to its chat, through *scan*.

    A command AutoBot has is returned as typed: the shared turn refuses it, so it reaches no model, and the scan
    would answer for it first.
    """
    await require_own_chat(message, request)
    return message.content if is_known_command(message.content) else scan(message.content, message.session_id)
