# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attachments whose chat is gone: which ones they are, and the removal of one that a person approved (#24033).

Until #24041 an administrator's delete of a chat left its attachments behind. They still count as in use, so the
removal of deleted files (``conversation_file_cleanup``) never comes to them. :func:`gone_chat_files` only reads.
:func:`mark_gone_chat_file` runs for an approved request only (``services.conversation_file_gone_chat_action``,
#17038); it looks at the chats again and refuses a file that one of them uses.

A chat counts as gone when it has neither a chat file nor a legacy transcript. That it was deleted is likely, not
known, so the request says what was looked for and how many chats were found. When not one chat file is found, the
folder is more likely missing than every chat deleted, so nothing is reported then.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from chat_history.legacy_transcripts import legacy_transcript_file

logger = get_logger(__name__)

# Every chat that has the file: the one it was uploaded to, and those it is linked to.
_USED_BY = """
    SELECT cf.file_id, cf.original_filename AS name, cf.file_size AS size, cf.is_deleted, cf.session_id,
           (SELECT json_group_array(sfa.session_id) FROM session_file_associations sfa
            WHERE sfa.file_id = cf.file_id) AS linked
    FROM conversation_files cf
"""
_IN_USE_SQL = f"""{_USED_BY}
    WHERE cf.is_deleted = 0 AND datetime(cf.uploaded_at) <= datetime('now', :age) AND NOT EXISTS (
        SELECT 1 FROM session_file_associations fresh
        WHERE fresh.file_id = cf.file_id AND datetime(fresh.associated_at) > datetime('now', :age))
    ORDER BY cf.uploaded_at, cf.file_id
"""  # nosec B608  # constants only, the age is bound
_ONE_SQL = f"{_USED_BY} WHERE cf.file_id = ?"  # nosec B608  # constants only, the id is bound


class GoneChatFiles(NamedTuple):
    """The files in use without a chat (``file_id``, ``name``, ``size``, ``session_id``), and what was looked at."""

    files: List[Dict[str, Any]]
    chats: int = 0  # chats that files name
    chats_found: int = 0


def min_age_seconds() -> int:
    """How long a file must be stored before its chat is looked for: a new chat may not be written yet."""
    return max(0, int(env("AUTOBOT_CONVERSATION_FILE_GONE_CHAT_MIN_AGE_SECONDS")))


def _chats_of(row) -> set[str]:
    return {row["session_id"], *json.loads(row["linked"])}


async def _chat_exists(chats, session_id: str) -> bool:
    """Whether the chat has a chat file or a transcript; also True for an id that cannot be looked up."""
    try:
        if await chats.session_exists(session_id):
            return True
        return await asyncio.to_thread(legacy_transcript_file, session_id) is not None
    except ValueError:
        logger.warning("The id %r of a chat with attachments cannot be looked up; its files stay", session_id)
        return True


def _any_chat_file(directory: str) -> bool:
    return next(Path(directory).glob("*_chat.json"), None) is not None


async def gone_chat_files(manager, open_chats: Callable[[], Any]) -> GoneChatFiles:
    """The files in use whose chats are all gone. Read only.

    *open_chats* gives the chat history manager; it is called only when there are files to look up.
    """
    connection = await manager._get_async_db_connection()
    try:
        async with connection.execute(_IN_USE_SQL, {"age": f"-{min_age_seconds()} seconds"}) as cursor:
            rows = await cursor.fetchall()
    finally:
        await connection.close()
    if not rows:
        return GoneChatFiles([])
    chats = open_chats()
    if not await asyncio.to_thread(_any_chat_file, chats.chats_directory()):
        logger.warning("No chat file was found, so no attachment is reported as left behind")
        return GoneChatFiles([])
    used = {session_id for row in rows for session_id in _chats_of(row)}
    there = {session_id for session_id in used if await _chat_exists(chats, session_id)}
    gone = [row for row in rows if not _chats_of(row) & there]
    files = [{key: row[key] for key in ("file_id", "name", "size", "session_id")} for row in gone]
    return GoneChatFiles(files, len(used), len(there))


async def _reason_to_keep(chats, row) -> str | None:
    """Why an approved file must stay after all, or ``None``."""
    if row is None:
        return "no such file record"
    if row["is_deleted"]:
        return "deleted since the request; its removal is asked for separately"
    if not await asyncio.to_thread(_any_chat_file, chats.chats_directory()):
        return "no chat file can be found at the moment"
    for session_id in sorted(_chats_of(row)):
        if await _chat_exists(chats, session_id):
            return "a chat uses it"
    return None


async def mark_gone_chat_file(manager, chats, file_id: str) -> str | None:
    """Mark one approved file as deleted; ``None`` when that is done, else why it stays.

    The write lock is taken before the chats are looked at, so no other process can link the file to one meanwhile.
    """
    async with manager._lock:
        connection = await manager._get_async_db_connection()
        try:
            await connection.execute("BEGIN IMMEDIATE")
            async with connection.execute(_ONE_SQL, (file_id,)) as cursor:
                row = await cursor.fetchone()
            if reason := await _reason_to_keep(chats, row):
                await connection.rollback()
                return reason
            await manager._soft_delete_file(connection, file_id)
            await connection.commit()
        finally:
            await connection.close()
    return None
