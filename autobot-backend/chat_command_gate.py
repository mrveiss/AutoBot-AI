# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Slash commands on every way in: the tests of "is this a command", and what a way that runs none does (#24482).

The chat's workflow routes run commands (``chat_workflow.slash_turn``). Any other way that takes a person's chat
message asks here and answers :data:`COMMANDS_UNAVAILABLE` to a command AutoBot knows, so that it is not handled as
an ordinary message. A client that keeps its own conversation (the compatible APIs) has commands of its own: there
only ``/secrets`` is AutoBot's concern.
"""

from __future__ import annotations

from typing import Any, Sequence

from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_constants import CategoryDefaults
from autobot_shared.time_utils import utc_timestamp
from chat_history.message_schema import message_text
from slash_command_handler import CommandType, get_slash_command_handler
from slash_secrets_command import secrets_command_args, stored_chat_text

logger = get_logger(__name__)

COMMANDS_UNAVAILABLE = "Commands that start with `/` are not available here. Use the AutoBot chat for them."


def is_chat_command(text: Any) -> bool:
    """Whether the chat's workflow routes read *text* as a command, one they know or not."""
    if not isinstance(text, str):
        return False
    return secrets_command_args(text) is not None or get_slash_command_handler().is_slash_command(text)


def is_known_command(text: Any) -> bool:
    """Whether *text* is a command AutoBot has: ``/secrets``, or a word ``parse_command`` knows."""
    if not is_chat_command(text):
        return False
    if secrets_command_args(text) is not None:
        return True
    return get_slash_command_handler().parse_command(text)[0] is not CommandType.UNKNOWN


def commands_refused(*texts: Any) -> str | None:
    """:data:`COMMANDS_UNAVAILABLE` when one of *texts* is a command AutoBot has, else None."""
    return COMMANDS_UNAVAILABLE if any(is_known_command(text) for text in texts) else None


def refuse_command(*texts: Any) -> None:
    """400 when one of *texts* is a command AutoBot has."""
    refused = commands_refused(*texts)
    if refused:
        raise HTTPException(status_code=400, detail=refused)


def command_reply(shape: type, message: Any) -> Any:
    """The answer to a chat message that is a command, as a *shape* reply; None for an ordinary message."""
    if not is_known_command(message.content):
        return None
    return shape(
        content=COMMANDS_UNAVAILABLE,
        role=CategoryDefaults.ROLE_ASSISTANT,
        session_id=message.session_id or "",
        timestamp=utc_timestamp(),
    )


def _hide_secret(turn: Any) -> bool:
    """Mask a ``/secrets`` command in one turn of a compatible-API conversation, in place; True when it held one.

    A model is given a turn's text blocks joined together, so a command and its value may lie in separate blocks:
    everything from the block where the command begins becomes its one masked line.
    """
    blocks = [block for block in turn.content if block.type == "text"] if isinstance(turn.content, list) else None
    texts = [turn.content] if blocks is None else [block.text for block in blocks]
    tails = ("".join(texts[start:]) for start in range(len(texts)))
    found = next(((i, tail) for i, tail in enumerate(tails) if secrets_command_args(tail) is not None), None)
    if found is None:
        return False
    start, line = found[0], stored_chat_text(found[1])
    if blocks is None:
        turn.content = line
        return True
    blocks[start].text = line
    for block in blocks[start + 1 :]:
        block.text = ""
    return True


def guard_client_turns(turns: Sequence[Any]) -> None:
    """A compatible-API conversation as it may reach a model: no ``/secrets`` value in any turn.

    400 when the newest user turn is the command. In older turns the command becomes its masked line, so a client
    that keeps its history can go on. The client's other commands are its own and pass as they are.
    """
    newest = next((turn for turn in reversed(turns) if turn.role == CategoryDefaults.ROLE_USER), None)
    held = [turn for turn in turns if _hide_secret(turn)]
    if any(turn is newest for turn in held):
        raise HTTPException(status_code=400, detail=COMMANDS_UNAVAILABLE)


def masked_model_input(value: Any) -> Any:
    """*value* with every ``/secrets`` command among its strings masked."""
    if isinstance(value, str):
        return stored_chat_text(value)
    if isinstance(value, list):
        return [masked_model_input(item) for item in value]
    if isinstance(value, dict):
        return {key: masked_model_input(item) for key, item in value.items()}
    return value


def guard_client_chat(request: Any) -> None:
    """A chat request that brings its own context and history: 400 when its message is a command AutoBot has.

    A ``/secrets`` command in the context or history is masked before either is passed on.
    """
    refuse_command(request.message)
    request.context = masked_model_input(request.context)
    request.chat_history = masked_model_input(request.chat_history)


def _typed_secret(message: Any) -> bool:
    """Whether a client's copy of a message is a ``/secrets`` command that is not the assistant's."""
    if not isinstance(message, dict):
        return False
    if CategoryDefaults.ROLE_ASSISTANT in (message.get("sender"), message.get("role")):
        return False
    return secrets_command_args(message_text(message)) is not None


def _masked(message: Any, kept: set) -> Any:
    """*message* with its command masked, unless the history already holds exactly this text."""
    if not _typed_secret(message) or message_text(message) in kept:
        return message
    text = message_text(message)
    named = stored_chat_text(text, named=True)  # the turn stores this one when the name was a secret's
    line = named if named in kept else stored_chat_text(text)
    return {**message, **{key: line for key in ("text", "content") if key in message}}


async def masked_saved_messages(chat_history_manager: Any, chat_id: str, messages: list) -> list:
    """A client's copy of a chat as it may be saved: no ``/secrets`` command stays as typed.

    A line the history already holds (the one the command's turn stored) is kept, so it is not saved twice.
    """
    if not any(_typed_secret(message) for message in messages):
        return messages
    try:
        kept = {message_text(entry) for entry in await chat_history_manager.load_session(chat_id)}
    except Exception as exc:  # noqa: BLE001 -- without the history every command is masked
        logger.warning("Saved chat: history not read, commands masked: %s", describe_failure(exc))
        kept = set()
    return [_masked(message, kept) for message in messages]
