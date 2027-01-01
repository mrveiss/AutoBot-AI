# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A memory write that raced its chat's delete takes itself back (#23894).

Accepted gap: a write queued for longer than the delete tombstone lives is still saved.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def undone_if_chat_deleted(session_id: str, store: str, remove: Callable[[], Awaitable[Any]]) -> bool:
    """Call after a write: True when the chat was deleted meanwhile, and *remove* took the row back."""
    from chat_history.conversation_tombstone import chat_was_deleted

    if not session_id or not await chat_was_deleted(session_id):
        return False
    try:
        await remove()
    except Exception as exc:  # noqa: BLE001 - a retry would skip the write and never come back to this row
        logger.error(
            "A row in the %s store for deleted session %s was not removed (%s)", store, session_id, type(exc).__name__
        )
    return True
