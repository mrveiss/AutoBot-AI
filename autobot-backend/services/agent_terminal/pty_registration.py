# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place an agent terminal's PTY is registered with the terminal manager for WebSocket logging."""

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def register_pty_with_terminal_manager(pty_session_id: str, conversation_id: str, owner: str | None) -> None:
    """
    Register a PTY session with the terminal session_manager for WebSocket logging.

    Issue #281: Extracted helper for PTY registration.
    Issue #14989: stamps `owner` -- the authenticated creator's username -- so
    api.terminal._lookup_terminal_session (#14960) recognises the session's creator as its owner. Without this,
    this writer's own connections were denied by the ownership gate: this session_configs entry is the same
    in-process dict api.terminal.terminal_websocket reads, and an entry with no "owner" key is unowned by
    construction. Called both when a session's shell is first created and when a later command starts one (#23105).

    ``api.terminal`` is imported here, not at module level: it imports this package (through the terminal handlers),
    so a module-level import is a cycle.

    Args:
        pty_session_id: PTY session ID to register
        conversation_id: Conversation ID for logging linkage
        owner: Authenticated creator's username, or None if unresolved
    """
    try:
        from api.terminal import session_manager

        session_manager.session_configs[pty_session_id] = {
            "security_level": "standard",
            "conversation_id": conversation_id,
            "owner": owner,
        }
        logger.info("Registered PTY session %s with conversation_id %s for logging", pty_session_id, conversation_id)
    except Exception as e:
        logger.error("Failed to register PTY session with session_manager: %s", e)
