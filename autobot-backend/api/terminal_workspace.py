# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The user terminal's workspace lease: taken at start, renewed while it is used, released at cleanup (#23105)."""

import asyncio
import re
import time
import uuid

from fastapi import HTTPException, Request

from autobot_shared.http_refusal import refusal_text_keeping_public_reason
from autobot_shared.logging_manager import get_logger
from services.agent_terminal.session_workspace import (
    GENERIC_REFUSAL,
    HEARTBEAT_INTERVAL_S,
    WorkspaceUnavailable,
    owner_key,
    release_workspace_hold,
    require_chat_owner,
    session_workspace_dir,
)
from services.agent_terminal.workspace_fence import CHAT_NOT_YOURS, bind_shell
from services.simple_pty import simple_pty_manager
from utils.chat_utils import get_chat_history_manager

logger = get_logger(__name__)

#: The terminal has no shell to write to; a fixed text (#17601).
NO_SHELL_REFUSAL = "command not run: the terminal has no shell"

#: Messages that use the shell, so renew its workspace lease; renewal runs at most once per interval.
WORKSPACE_USING_MESSAGES = frozenset({"input", "terminal_stdin"})


class TerminalInputRefused(HTTPException):
    """REST input refused: the terminal's workspace grant cannot be confirmed. 409 with a fixed text only (#17601)."""

    def __init__(self, reason: str) -> None:
        super().__init__(status_code=409, detail=reason)


#: Characters that make the shell accept the buffered line: Enter (CR, LF) and readline's ``operate-and-get-next``
#: (Ctrl+O, bash's default binding). A custom ``inputrc`` can bind others; those are not enumerable from here.
LINE_SUBMITTING_CHARS = ("\r", "\n", "\x0f")


def text_submits_line(text: object) -> bool:
    """Whether *text* makes the shell accept a line: what runs something, so what the workspace is confirmed for."""
    return isinstance(text, str) and any(char in text for char in LINE_SUBMITTING_CHARS)


def message_submits_line(message: dict) -> bool:
    """Whether a terminal websocket *message* submits a line (``input`` carries ``text`` or ``content``)."""
    return text_submits_line(message.get("text") or message.get("content", ""))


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
    _refusal: str = GENERIC_REFUSAL

    @staticmethod
    def first_submitted_line(text: str) -> str:
        """The text up to the first character that makes the shell accept a line (Enter or Ctrl+O), stripped."""
        return re.split("[" + "".join(LINE_SUBMITTING_CHARS) + "]", text)[0].strip()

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

    async def _renew_workspace(self, submits_line: bool = False) -> bool:
        """Confirm the workspace grant while the terminal is used; False if it can no longer be (#23105, #23221).

        Input that submits a line is confirmed every time, at the generation this holder was granted: that is what
        starts a command, and a holder of an earlier grant is refused with the fixed reassigned message. Every other
        keystroke renews at most once per interval, so a keystroke costs no database round trip.
        """
        if not self.pty_process:  # no shell, so no use of the workspace to keep alive
            self._refusal = GENERIC_REFUSAL
            await self.send_message({"type": "error", "content": NO_SHELL_REFUSAL})
            return False
        if not submits_line and time.monotonic() - self._last_renewal < HEARTBEAT_INTERVAL_S:
            return True
        try:
            self.workspace_dir = await self._lease_workspace()
        except WorkspaceUnavailable as exc:
            self._refusal = exc.public_detail  # a fixed text only (#17601): the socket and the REST 409 agree
            refusal = refusal_text_keeping_public_reason(exc, "command not run")  # a fixed text only (#17601)
            await self.send_message({"type": "error", "content": refusal})
            return False
        if not self._rejoin_shell():
            self._refusal = GENERIC_REFUSAL
            await self.send_message({"type": "error", "content": NO_SHELL_REFUSAL})
            return False
        self._last_renewal = time.monotonic()
        return True

    def _rejoin_shell(self) -> bool:
        """After a fence closed this terminal's shell, start a new one in the regranted workspace (#23221).

        Its output reader ended with the old shell's close event, so it is started again. False if no shell can start.
        A reader still running is left alone on purpose: it reads ``self.pty_process`` on every pass, so it follows the
        new shell without a restart.
        """
        if self.pty_process.is_alive():
            return True
        new_pty = self._create_shell(simple_pty_manager)
        if not new_pty:  # the old handle stays, so the next input retries the rejoin
            return False
        self.pty_process = new_pty
        reader = getattr(self, "pty_output_task", None)
        if reader is None or reader.done():
            self.pty_output_task = asyncio.create_task(self._read_pty_output())
        return True

    async def send_confirmed_line(self, text: str) -> bool:
        """Write a submitted line after confirming the grant once more, with no await between the check and the write.

        The caller's records (transcript, audit, chat save, block check) await between the first confirmation and
        here; this one is the last gate before the shell, so a holder reassigned in that gap writes nothing (#23221).
        """
        if not await self._renew_workspace(True):
            return False
        if not await self.send_to_terminal(text):  # the client was told; the line did not reach the shell
            self._refusal = GENERIC_REFUSAL
            return False
        return True

    async def _renew_for_input(self, message: dict) -> bool:
        """Confirm the workspace for one input message: unthrottled when it submits a line (#23221)."""
        return await self._renew_workspace(message_submits_line(message))

    async def _require_workspace_for_input(self, text: str) -> None:
        """REST input's gate: the socket's confirm, but a refusal raises ``TerminalInputRefused`` for the route."""
        if not await self._renew_workspace(text_submits_line(text)):
            raise TerminalInputRefused(self._refusal)

    async def send_gated_input(self, text: str) -> None:
        """REST input, gated like the socket's: a submitted line goes through the last gate, ``send_confirmed_line``."""
        if text_submits_line(text):
            if not await self.send_confirmed_line(text):
                raise TerminalInputRefused(self._refusal)
            return
        await self._require_workspace_for_input(text)
        await self.send_to_terminal(text)

    def _create_shell(self, manager) -> object:
        """Start this terminal's shell in its workspace; its hold is recorded so a fence of it closes the shell."""
        pty = manager.create_session(self.session_id, initial_cwd=self.workspace_dir)
        if pty:
            bind_shell(self.workspace_holder, self.session_id, manager, pty)
        return pty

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
