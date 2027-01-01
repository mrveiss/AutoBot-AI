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

from .turn_language_prompt import voice_turn_stamp
from .turn_marks import mark_turn, own_turn_id, write_finishes

logger = get_logger(__name__)


def _is_retry(last: dict, message: str, stamp: dict) -> bool:
    """True when *last* is this same, still unanswered message of the person, in the same language."""
    if last.get("sender") != "user" or (last.get("text") or "").strip() != (message or "").strip():
        return False
    stored = last.get("metadata") or {}
    return not stamp or stored.get("turn_language") == stamp["turn_language"]


@write_finishes(None)
async def persist_user_message(_manager: Any, session_id: str, message: str, context: dict | None = None) -> None:
    """Persist user message immediately to prevent data loss on restart.

    Bug fix: de-duplicate retries. When a previous turn failed, the user
    often re-sends the same text. If the last persisted message is an
    identical, still-unanswered user message, skip writing a duplicate so
    the session does not accumulate repeated user turns with no reply.

    A voice turn's language is stored with it (#20113). The same words spoken in
    another language are another message, so the newer language is the one kept.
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
        stamp = voice_turn_stamp(context)
        if existing and _is_retry(existing[-1], message, stamp):
            logger.debug("Skipping duplicate user message (retry) for session=%s", session_id)
            mark_turn("user_message_stored")
            return

        await chat_mgr.add_message(
            sender="user",
            text=message,
            message_type="default",
            session_id=session_id,
            **({"raw_data": stamp} if stamp else {}),
        )
        mark_turn("user_message_stored")
        logger.debug("✅ Persisted user message immediately: session=%s", session_id)
    except Exception as persist_error:
        logger.error("Failed to persist user message immediately: %s", persist_error)
