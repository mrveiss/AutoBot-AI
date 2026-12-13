# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The directory an agent command from a chat runs in: the chat's company workspace (#23105).

A chat bound to a Company OS company runs its commands in that company's workspace (the live lease,
``llc.services.workspace_lease``), never in the installation root. A chat with no company, or a company with no
live workspace, has nowhere to run: the command is refused with a stated reason rather than falling back to the
installation root, because that fallback is the defect this closes.
"""

import os
from typing import Any, Optional

from autobot_shared.logging_manager import get_logger
from constants.path_constants import PATH
from llc.services.workspace_lease import company_workspace_path
from security.named_company import parse_uuid
from security.session_owner_errors import SessionOwnerUnreadable
from user_management.database import get_async_session_factory

logger = get_logger(__name__)

#: Session metadata keys: the resolved working directory, and the reason there is none.
WORKSPACE_KEY = "workspace_dir"
REFUSAL_KEY = "workspace_refusal"


class WorkspaceUnavailable(Exception):
    """The chat has no workspace to run commands in; ``str(exc)`` is the stated reason."""


def _usable_directory(path: str) -> str:
    """*path* resolved, if it is an existing directory that is not the installation root."""
    resolved = os.path.realpath(path)
    if resolved == os.path.realpath(str(PATH.PROJECT_ROOT)):
        raise WorkspaceUnavailable("the company workspace is the installation root")
    if not os.path.isdir(resolved):
        raise WorkspaceUnavailable("the company workspace directory does not exist")
    return resolved


async def _chat_company(chat_history_manager: Any, conversation_id: Optional[str]):
    if not conversation_id:
        raise WorkspaceUnavailable("the session is not bound to a chat, so it has no company workspace")
    if not chat_history_manager:
        raise WorkspaceUnavailable("the chat's company cannot be read")
    try:
        company = parse_uuid(await chat_history_manager.get_session_company(conversation_id))
    except SessionOwnerUnreadable:
        raise WorkspaceUnavailable("the chat's company could not be read") from None
    if company is None:
        raise WorkspaceUnavailable("the chat belongs to no company, so it has no workspace")
    return company


async def conversation_workspace(chat_history_manager: Any, conversation_id: Optional[str]) -> str:
    """The working directory for commands from *conversation_id*, or ``WorkspaceUnavailable`` with the reason."""
    company = await _chat_company(chat_history_manager, conversation_id)
    async with get_async_session_factory()() as db:
        path = await company_workspace_path(db, company)
    if not path:
        raise WorkspaceUnavailable("the company has no live workspace")
    return _usable_directory(path)


async def stamp_workspace(chat_history_manager: Any, conversation_id: Optional[str], metadata: dict) -> Optional[str]:
    """Resolve the workspace into *metadata* (server-set: any caller-supplied value is overwritten); None if refused."""
    metadata.pop(WORKSPACE_KEY, None)
    metadata.pop(REFUSAL_KEY, None)
    try:
        metadata[WORKSPACE_KEY] = await conversation_workspace(chat_history_manager, conversation_id)
    except WorkspaceUnavailable as exc:
        metadata[REFUSAL_KEY] = f"command not run: {exc}"
        logger.warning("Agent command workspace refused: %s", exc)
        return None
    return metadata[WORKSPACE_KEY]
