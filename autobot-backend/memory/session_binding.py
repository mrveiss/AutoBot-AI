# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one gate between a request's ``session_id`` and session-keyed working memory (#16968).

``WorkingMemoryService`` is keyed by ``session_id`` alone and checks no owner, while the
``session_id`` in an agent request's ``context`` is whatever the caller wrote (on the A2A
path, a peer). So an agent must not hand that value to working memory. It asks here, and
gets the session back only when the request's *verified* user owns it:

- The user is never read from ``context``. ``stamp_trusted_user`` overwrites the reserved
  key from the request's own ``user_id`` field, which only an authenticated producer sets.
- The owner is the canonical conversation owner (``verified_conversation_owner``).
- Fail closed: no verified user, no session, another user's session, or an owner that
  cannot be read -- all answer None, and the agent makes no read and no write.
"""

from typing import Any, Dict, Mapping

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: Reserved context key holding the verified user; always overwritten, never caller-supplied.
TRUSTED_USER_KEY = "_verified_user_id"


def stamp_trusted_user(context: Mapping[str, Any] | None, user_id: str | None) -> Dict[str, Any]:
    """A copy of *context* whose verified user is *user_id* (or absent), whatever the caller sent."""
    stamped = dict(context or {})
    stamped.pop(TRUSTED_USER_KEY, None)
    if isinstance(user_id, str) and user_id.strip():
        stamped[TRUSTED_USER_KEY] = user_id
    return stamped


def _chat_history_manager() -> Any:
    """The process-wide ChatHistoryManager, or None before startup."""
    from utils.resource_factory import ResourceFactory  # noqa: PLC0415 -- avoids an import cycle

    return ResourceFactory.get_initialized_chat_history_manager()


async def owned_session_id(context: Mapping[str, Any] | None, chat_history_manager: Any = None) -> str | None:
    """The context's ``session_id`` if the verified user owns it, else None (fail closed)."""
    user = (context or {}).get(TRUSTED_USER_KEY)
    session_id = (context or {}).get("session_id")
    if not (isinstance(user, str) and user and isinstance(session_id, str) and session_id):
        return None
    from services.agent_terminal.conversation_owner import verified_conversation_owner  # noqa: PLC0415

    try:
        manager = chat_history_manager or _chat_history_manager()
        if manager is None:
            # redundant since #22605 (verified_conversation_owner refuses a missing manager); kept as defence in depth
            logger.warning("Refusing working memory for session %s: no chat history manager", session_id[:8])
            return None
        owner = await verified_conversation_owner(manager, session_id)
    except Exception as exc:
        logger.warning("Refusing working memory for session %s: its owner is unreadable: %s", session_id[:8], exc)
        return None
    if owner != user:
        logger.warning("Refusing working memory for session %s: not owned by the request's user", session_id[:8])
        return None
    return session_id
