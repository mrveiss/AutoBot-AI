# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat turn that is a slash command: the reply, and the turn of a ``/secrets`` command (#24470).

A ``/secrets`` turn can carry a secret's value, so it is handled before the graph: no checkpoint, plugin hook or
model sees it, and the history keeps the masked text. The command acts as the person of the chat's HTTP request,
which the chat routes put in the server-built auth scope under :data:`HTTP_REQUEST_SCOPE_KEY`; nothing from the
message or the request body's ``context`` is read for it.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import List

from async_chat_workflow import WorkflowMessage
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from slash_command_handler import SlashCommandResult, assessment_caller, get_slash_command_handler
from slash_secrets_command import SecretsCommand, secrets_command_args, stored_chat_text

logger = get_logger(__name__)

HTTP_REQUEST_SCOPE_KEY = "http_request"


async def _reply(
    session_id: str, result: SlashCommandResult, workflow_messages: List[WorkflowMessage], kept_line: str | None = None
):
    """Yield the command's response and persist it.

    *kept_line* is the text the history holds for the person's message, for the client to take over (#24482).
    """
    from chat_history import ChatHistoryManager

    message = WorkflowMessage(
        type="response",
        content=result.content,
        metadata={
            "message_type": "slash_command",
            "command_type": result.command_type.value,
            "success": result.success,
            "file_paths": result.file_paths,
            **({"user_message_text": kept_line} if kept_line else {}),
        },
    )
    workflow_messages.append(message)
    yield message

    try:
        chat_history = ChatHistoryManager()
        await chat_history.add_message(
            sender="assistant", text=result.content, message_type="slash_command", session_id=session_id
        )
    except Exception as persist_error:
        logger.error("Failed to persist slash command response: %s", persist_error)


async def handle_slash_command(session_id: str, message: str, workflow_messages: List[WorkflowMessage]):
    """Handle slash command execution. Yields command response and persists."""
    logger.info("[ChatWorkflowManager] Processing slash command: %s", stored_chat_text(message)[:50])
    result = await get_slash_command_handler().execute(message, chat_id=session_id)
    async for item in _reply(session_id, result, workflow_messages):
        yield item


@contextmanager
def command_caller(auth_scope: dict | None):
    """For this turn, the assessment commands see the request of the person who sent it."""
    token = assessment_caller.set((auth_scope or {}).get(HTTP_REQUEST_SCOPE_KEY))
    try:
        yield
    finally:
        assessment_caller.reset(token)


async def secrets_turn(manager, session_id: str, message: str, auth_scope: dict | None):
    """The whole turn of a ``/secrets`` command, as the caller in *auth_scope* (none: refused)."""
    request = (auth_scope or {}).get(HTTP_REQUEST_SCOPE_KEY)
    command = SecretsCommand(secrets_command_args(message), session_id, request)
    try:
        result = await command.execute()  # first: only then is it known whether the typed name is a secret's
    finally:  # also when the client goes away mid-command, as the store may have changed by then
        line = stored_chat_text(message, command.named_secret)
        write = fire_and_forget(manager._persist_user_message(session_id, line), name="secrets-command-history")
        await asyncio.shield(write)  # a cancelled turn leaves the write running
    async for item in _reply(session_id, result, [], line):
        yield item
