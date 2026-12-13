# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The user terminal's workspace lease: taken at start, renewed while it is used, released at cleanup (#23105)."""

import time

from fastapi import HTTPException, Request

from autobot_shared.logging_manager import get_logger
from llc.services.workspace_lease import LEASE_TTL_SECONDS
from services.agent_terminal.session_workspace import (
    WorkspaceUnavailable,
    conversation_workspace,
    release_workspace,
    require_chat_owner,
    user_owner,
    user_workspace,
    workspace_owner,
)
from utils.chat_utils import get_chat_history_manager

logger = get_logger(__name__)

#: Messages that use the shell, so renew its workspace lease; renewal runs at most once per interval.
WORKSPACE_USING_MESSAGES = frozenset({"input", "terminal_stdin"})
WORKSPACE_RENEW_INTERVAL_S = LEASE_TTL_SECONDS // 8


async def require_terminal_chat_owner(http_request: Request, conversation_id: str | None, owner: str | None) -> None:
    """403 unless the authenticated *owner* owns the chat the terminal is linked to (#23105): a client-chosen
    ``conversation_id`` must not hand another user's chat workspace to this terminal."""
    if not conversation_id:
        return
    try:
        await require_chat_owner(get_chat_history_manager(http_request), conversation_id, owner)
    except WorkspaceUnavailable as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None


def terminal_principal(config: dict) -> dict:
    """The constructor arguments naming the authenticated principal a session was created for (#23105)."""
    return {"owner": config.get("owner"), "org_id": config.get("org_id")}


class TerminalWorkspaceMixin:
    """The workspace half of ``TerminalWebSocket``; its host supplies the attributes read below."""

    session_id: str
    conversation_id: str | None
    owner: str | None
    org_id: str | None
    chat_history_manager: object
    workspace_dir: str | None = None
    _last_renewal: float = 0.0

    async def _lease_workspace(self) -> str:
        """The terminal's workspace, leased now: its chat's (the caller must own it), else the user's own (#23105)."""
        holder = f"terminal:{self.session_id}"
        if self.conversation_id:
            return await conversation_workspace(self.chat_history_manager, self.conversation_id, self.owner, holder)
        return await user_workspace(self.owner, self.org_id, holder)

    async def _renew_workspace(self) -> bool:
        """Renew the lease while the terminal is used, at most once per interval; False if it can no longer be."""
        if time.monotonic() - self._last_renewal < WORKSPACE_RENEW_INTERVAL_S:
            return True
        try:
            await self._lease_workspace()
        except WorkspaceUnavailable as exc:
            await self.send_message({"type": "error", "content": f"command not run: {exc}"})
            return False
        self._last_renewal = time.monotonic()
        return True

    async def _release_workspace(self) -> None:
        """Hand this terminal's hold on the workspace back; a failure is logged and never fails the cleanup."""
        owner = workspace_owner(self.conversation_id) if self.conversation_id else user_owner(self.owner or "")
        try:
            await release_workspace(owner, f"terminal:{self.session_id}")
        except Exception:
            logger.exception("Could not release the workspace of terminal %s; the lease will expire", self.session_id)

    def _get_session_cwd(self) -> str | None:
        """The directory the shell started in (its chat's workspace), or None: never the installation root."""
        return self.workspace_dir
