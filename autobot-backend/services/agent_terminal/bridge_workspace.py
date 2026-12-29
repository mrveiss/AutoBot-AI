# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a chat's filesystem tool call may use the chat's own workspace (#22474).

Runs in the main process, where the chat history and the accounts are. The answer is the chat and its company,
signed into the run token of an in-process call and handed to a worker beside its token; the bridge derives the
folder from the two. The checks are
the terminal's: the account owns the chat (a participant does not), and the chat has a company. No lease is taken.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from autobot_shared.logging_manager import get_logger
from services.mcp_tool_routes import WRITE_TOOLS
from user_management.database import db_session_context
from user_management.services.user_service import UserService
from utils.resource_factory import ResourceFactory
from utils.workspaces_root import session_workspace_path, workspace_owner

from .session_workspace import _chat_company, _session_directory, _workspaces_root, require_chat_owner

logger = get_logger(__name__)


async def _account_name(user_id: str) -> str | None:
    """The username of the account *user_id*: what a chat records as its owner."""
    async with db_session_context() as session:
        user = await UserService(session).get_user(uuid.UUID(user_id))
    return None if user is None else user.username


async def _require_workspace_user(chats: object, conversation_id: str, user_id: str) -> None:
    """Who may use a chat's workspace: its owner only, as for the chat's terminal (#22474); widen it here.

    Being a participant of a shared chat, an organisation administrator or a log-only pass does not count.
    """
    await require_chat_owner(chats, conversation_id, await _account_name(user_id))


async def _own_company(user_id: str, conversation_id: str, create: bool) -> uuid.UUID:
    """The company of a chat *user_id* owns, its folder made first when *create*; raises for anything else."""
    chats = ResourceFactory.get_initialized_chat_history_manager()
    if chats is None:  # nothing to check the chat against, so the account is not looked up either
        raise LookupError("no chat history")
    await _require_workspace_user(chats, conversation_id, user_id)
    company = await _chat_company(chats, conversation_id)
    if create:  # made as a terminal would make it: 0o700, and checked for containment
        root = _workspaces_root()
        folder = session_workspace_path(Path(root), company, workspace_owner(conversation_id))
        await asyncio.to_thread(_session_directory, folder, root)
    return company


async def workspace_claim_for(tool_name: str, user_id: str | None, session_id: str | None) -> dict:
    """The ``workspace_company`` and ``chat_session_id`` of a filesystem call's own workspace; empty for every doubt."""
    if not user_id or not session_id:
        return {}
    try:
        company = await _own_company(user_id, session_id, tool_name in WRITE_TOOLS)
    except Exception as exc:  # noqa: BLE001 - whatever cannot be confirmed leaves the temporary folder only
        logger.info("No workspace for this chat's %s call: %s", tool_name, type(exc).__name__)
        return {}
    return {"workspace_company": str(company), "chat_session_id": session_id}
