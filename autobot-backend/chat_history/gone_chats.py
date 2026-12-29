# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a chat is gone, for whoever removes what a deleted chat left behind (#21383).

A listing that fails answers "no chats", which would make every chat look deleted. So each chat is asked for by
its file, and nothing is judged when the chats cannot be read.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def _holds_a_chat(directory: str) -> bool:
    with os.scandir(directory) as entries:
        return any(
            e.name.endswith("_chat.json") or (e.name.startswith("chat_") and e.name.endswith(".json")) for e in entries
        )


async def judging_chat_manager(manager: Any = None) -> Any:
    """*manager*, or the application's chat history; refused when it cannot say which chats exist.

    A chats directory holding no chat file at all is refused too: an unmounted volume looks like that.
    """
    if manager is None:
        from utils.resource_factory import ResourceFactory

        manager = ResourceFactory.get_initialized_chat_history_manager()
    if manager is None:
        raise RuntimeError("the chat history is not initialised; no chat can be judged deleted")
    try:
        readable = await asyncio.to_thread(_holds_a_chat, manager._get_chats_directory())
    except OSError as exc:
        raise RuntimeError("the chats directory cannot be read; no chat can be judged deleted") from exc
    if not readable:
        raise RuntimeError("the chats directory holds no chat; no chat can be judged deleted")
    return manager


async def chat_is_gone(manager: Any, chat_id: str) -> bool:
    """Only the absence of the chat file says so. An id that cannot name a file is kept."""
    try:
        return not await manager.session_exists(chat_id)
    except ValueError as exc:
        logger.warning("A chat id could not be checked, what it owns is kept: %s", type(exc).__name__)
        return False
