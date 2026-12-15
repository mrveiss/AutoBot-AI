# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The user terminal's workspace lease: taken at start, renewed while it is used, released at cleanup (#23105)."""

import time
import uuid

from fastapi import HTTPException, Request

from autobot_shared.logging_manager import get_logger
from services.agent_terminal.session_workspace import (
    HEARTBEAT_INTERVAL_S,
    WorkspaceUnavailable,
    owner_key,
    release_workspace_hold,
    require_chat_owner,
    session_workspace_dir,
)
from utils.chat_utils import get_chat_history_manager

logger = get_logger(__name__)

#: The one 403 detail a client sees when its terminal's chat cannot be verified as its own (#23105, #17601).
CHAT_NOT_YOURS = "the chat could not be verified as yours"

#: Messages that use the shell, so renew its workspace lease; renewal runs at most once per interval.
WORKSPACE_USING_MESSAGES = frozenset({"input", "terminal_stdin"})


async def require_terminal_chat_owner(http_request: Request, conversation_id: str | None, owner: str | None) -> None:
    """403 unless the authenticated *owner* owns the chat the terminal is linked to (#23105): a client-chosen
    ``conversation_id`` must not hand another user's chat workspace to this terminal."""
    if not conversation_id:
        return
    try:
        await require_chat_owner(get_chat_history_manager(http_request), conversation_id, owner)
    except WorkspaceUnavailable as exc:  # the reason is logged; the client gets one fixed refusal (#17601)
        logger.warning("Terminal chat %s refused for its caller: %s", conversation_id, exc)
        raise HTTPException(status_code=403, detail=CHAT_NOT_YOURS) from None


def terminal_principal(config: dict) -> dict:
    """The constructor arguments naming the authenticated principal a session was created for (#23105)."""
    return {"owner": config.get("owner"), "org_id": config.get("org_id"), "principal_id": config.get("principal_id")}


class TerminalWorkspaceMixin:
    """The workspace half of ``TerminalWebSocket``; its host supplies the attributes read below."""

    session_id: str
    conversation_id: str | None
    owner: str | None
    principal_id: str | None
    org_id: str | None
    chat_history_manager: object
    workspace_dir: str | None = None
    _last_renewal: float = 0.0
    _workspace_holder: str | None = None

    @property
    def workspace_holder(self) -> str:
        """This connection's own holder id: two connections of one session (on other workers) must not share a hold."""
        if self._workspace_holder is None:
            self._workspace_holder = f"terminal:{self.session_id}:{uuid.uuid4().hex}"
        return self._workspace_holder

    async def _lease_workspace(self) -> str:
        """The terminal's workspace, leased now: its chat's (the caller must own it), else the user's own (#23105)."""
        return await session_workspace_dir(
            self.chat_history_manager,
            self.conversation_id,
            self.owner,
            self.principal_id,
            self.org_id,
            self.workspace_holder,
        )

    async def _renew_workspace(self) -> bool:
        """Renew the lease while the terminal is used, at most once per interval; False if it can no longer be."""
        if not self.pty_process:  # no shell, so no use of the workspace to keep alive
            await self.send_message({"type": "error", "content": "command not run: the terminal has no shell"})
            return False
        if time.monotonic() - self._last_renewal < HEARTBEAT_INTERVAL_S:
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
        try:
            owner = owner_key(self.conversation_id, self.principal_id)
            await release_workspace_hold(owner, self.workspace_holder)
        except Exception:
            logger.exception("Could not release the workspace of terminal %s; the lease will expire", self.session_id)

    def _get_session_cwd(self) -> str | None:
        """The directory the shell started in (its chat's workspace), or None: never the installation root."""
        return self.workspace_dir
