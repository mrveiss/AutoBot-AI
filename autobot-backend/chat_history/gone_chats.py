# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a chat is gone, for whoever removes what a deleted chat left behind (#21383, #24033).

A chat counts as gone when both folders can be read and hold neither a chat file nor a legacy transcript of it: a
file that cannot be looked at is not a missing one. A listing of chats that fails answers "no chats", so each chat is
asked for by its file. When not one chat file is found, the folder is more likely missing than every chat deleted, so
no chat is judged then.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any, NamedTuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.store_authority import legacy_conversation_transcripts_dir
from chat_history.legacy_transcripts import legacy_transcript_file

logger = get_logger(__name__)


class ChatFolders(NamedTuple):
    """The file names in the two folders a chat can be in; no transcripts when that folder does not exist."""

    chats: frozenset[str]
    transcripts: frozenset[str] | None


def _names(directory: str) -> frozenset[str] | None:
    """What the folder holds, None when there is no such folder. Every other error is raised."""
    try:
        return frozenset(os.listdir(directory))
    except FileNotFoundError:
        return None


def is_chat_file(name: str) -> bool:
    """Either of the two names a chat file can have: ``<id>_chat.json``, or the older ``chat_<id>.json``."""
    return name.endswith("_chat.json") or (name.startswith("chat_") and name.endswith(".json"))


def read_chat_folders(directory: str) -> ChatFolders | None:
    """Both folders, or None when there is not one chat file. Raises ``OSError`` for a folder that cannot be read."""
    chats = _names(directory) or frozenset()
    if not any(map(is_chat_file, chats)):
        return None
    return ChatFolders(chats, _names(str(legacy_conversation_transcripts_dir())))


async def chat_exists(chats: Any, folders: ChatFolders, session_id: str) -> bool:
    """Whether the chat has a chat file or a transcript; also True for an id that cannot be looked up."""
    try:
        if await chats.session_exists(session_id):
            return True
        if await asyncio.to_thread(legacy_transcript_file, session_id) is not None:
            return True
    except ValueError:
        logger.warning("The chat id %r cannot be looked up; what it owns stays", session_id)
        return True
    # Both lookups also say no for a file they cannot look at. Its name in the folder says that it is there.
    chat_files = {f"{session_id}_chat.json", f"chat_{session_id}.json"}
    return bool(folders.chats & chat_files) or f"{session_id}.json" in (folders.transcripts or ())


class ReadableChats(NamedTuple):
    """A chat history whose folder was read and holds chats: the only thing that may judge a chat gone."""

    manager: Any
    folders: ChatFolders

    async def is_gone(self, chat_id: str) -> bool:
        return not await chat_exists(self.manager, self.folders, chat_id)


async def readable_chats(manager: Any = None) -> ReadableChats:
    """*manager*, or the application's chat history; refused when it cannot say which chats exist."""
    if manager is None:
        from utils.resource_factory import ResourceFactory

        manager = ResourceFactory.get_initialized_chat_history_manager()
    if manager is None:
        raise RuntimeError("the chat history is not initialised; no chat can be judged deleted")
    try:
        folders = await asyncio.to_thread(read_chat_folders, manager.chats_directory())
    except OSError as exc:
        raise RuntimeError("the chats directory cannot be read; no chat can be judged deleted") from exc
    if folders is None:
        raise RuntimeError("the chats directory holds no chat; no chat can be judged deleted")
    return ReadableChats(manager, folders)
