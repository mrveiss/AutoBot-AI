# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who owns the conversation that drives an agent-terminal session (#17053).

Sessions the chat workflow creates carry no caller, so their owner is resolved
the way the chat ownership gate resolves a conversation's: the session file's
owner (the record of truth, THREAT_MODEL.md section 2), else the grant the gate
writes -- to Redis only -- when it hands a never-owned conversation to its first
caller (legacy_migration), which the message now being processed has just
passed. None, from either an absent owner or a failed read, leaves the session
admin-only.
"""

from typing import Any, Optional

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


class ConversationNotOwnedError(PermissionError):
    """A caller named a conversation it does not own when creating a session (#17422).

    Raised for someone else's conversation and for one with no resolvable owner
    alike, so the refusal never says which.
    """


async def conversation_owner(chat_history_manager: Any, conversation_id: Optional[str]) -> Optional[str]:
    """The conversation's owner username, or None.

    With no history manager there is no owner record to read, and the Redis grant
    proves nothing without it (#22664), so the session is admin-only (#17053).
    """
    if not conversation_id:
        return None
    if chat_history_manager is None:
        logger.warning("No owner for conversation %s: no chat history manager", conversation_id[:8])
        return None
    return await _durable_owner(chat_history_manager, conversation_id) or await _granted_owner(conversation_id)


async def verified_conversation_owner(chat_history_manager: Any, conversation_id: str) -> Optional[str]:
    """The owner a caller's claim on ``conversation_id`` is checked against (#17422), or None.

    Unlike ``conversation_owner``, an owner record that cannot be read refuses
    rather than falling through to the Redis grant: the chat ownership gate
    grants a conversation whose file it cannot read to its next caller, so a
    grant written then proves nothing about who owns it. A missing manager (#22605)
    is the same case: nothing can be read, so it refuses without consulting the grant.
    """
    if chat_history_manager is None:
        logger.warning("Refusing a claim on conversation %s: no chat history manager", conversation_id[:8])
        raise ConversationNotOwnedError(conversation_id)
    try:
        durable = await _read_durable_owner(chat_history_manager, conversation_id)
    except Exception as exc:
        logger.warning("Refusing a claim on conversation %s: its owner is unreadable: %s", conversation_id[:8], exc)
        raise ConversationNotOwnedError(conversation_id) from exc
    return durable or await _granted_owner(conversation_id)


async def _durable_owner(chat_history_manager: Any, conversation_id: str) -> Optional[str]:
    """The owner recorded in the chat session file, or None -- also when it cannot be read."""
    try:
        return await _read_durable_owner(chat_history_manager, conversation_id)
    except Exception as exc:
        logger.warning("Could not read the owner of conversation %s: %s", conversation_id[:8], exc)
        return None


async def _read_durable_owner(chat_history_manager: Any, conversation_id: str) -> Optional[str]:
    """The owner recorded in the chat session file, or None; a failed read raises."""
    if not chat_history_manager:
        return None
    owner = await chat_history_manager.get_session_owner(conversation_id)
    return owner if isinstance(owner, str) and owner else None


async def _granted_owner(conversation_id: str) -> Optional[str]:
    """The owner the chat ownership gate recorded in Redis, or None."""
    from autobot_shared.redis_client import get_redis_client  # noqa: PLC0415 -- read at call time
    from security.session_ownership import SessionOwnershipValidator  # noqa: PLC0415 -- avoids an import cycle

    try:
        redis = await get_redis_client(async_client=True, database="main")
        owner = await SessionOwnershipValidator(redis).get_session_owner(conversation_id) if redis else None
    except Exception as exc:
        logger.warning("Could not read the granted owner of conversation %s: %s", conversation_id[:8], exc)
        return None
    return owner if isinstance(owner, str) and owner else None
