# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Store the person's message of a turn at once (``ChatWorkflowManager._persist_user_message``).

Moved out of ``manager`` (#16805): the write is let finish when the turn is cancelled, and the turn remembers
that it happened, so a turn that ends early stores its message exactly once.
"""

from __future__ import annotations

from typing import Any

from autobot_shared.logging_manager import get_logger

from .turn_marks import mark_turn, own_turn_id, write_finishes

logger = get_logger(__name__)


@write_finishes(None)
async def persist_user_message(_manager: Any, session_id: str, message: str) -> None:
    """Persist user message immediately to prevent data loss on restart.

    Bug fix: de-duplicate retries. When a previous turn failed, the user
    often re-sends the same text. If the last persisted message is an
    identical, still-unanswered user message, skip writing a duplicate so
    the session does not accumulate repeated user turns with no reply.
    """
    from chat_history import ChatHistoryManager

    own_turn_id()  # from here on only a checkpoint with this id is this turn's (#16805)
    try:
        chat_mgr = ChatHistoryManager()

        # Read the tail for de-dup in its OWN guard: a read failure
        # (permission/corruption) must never block persisting the write.
        try:
            existing = await chat_mgr.load_session(session_id)
        except Exception:  # noqa: BLE001
            existing = []
        if existing:
            last = existing[-1]
            if last.get("sender") == "user" and (last.get("text") or "").strip() == (message or "").strip():
                logger.debug("Skipping duplicate user message (retry) for session=%s", session_id)
                mark_turn("user_message_stored")
                return

        await chat_mgr.add_message(
            sender="user",
            text=message,
            message_type="default",
            session_id=session_id,
        )
        mark_turn("user_message_stored")
        logger.debug("✅ Persisted user message immediately: session=%s", session_id)
    except Exception as persist_error:
        logger.error("Failed to persist user message immediately: %s", persist_error)
