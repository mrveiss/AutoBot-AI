# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attachments whose chat is gone: which ones they are, and the removal of one that a person approved (#24033).

Until #24041 an administrator's delete of a chat left its attachments behind. They still count as in use, so the
removal of deleted files (``conversation_file_cleanup``) never comes to them. :func:`gone_chat_files` only reads.
:func:`mark_gone_chat_file` runs for an approved request only (``services.conversation_file_gone_chat_action``,
#17038); it looks at the chats again and refuses a file that one of them uses.

A chat counts as gone when both folders can be read and hold neither a chat file nor a legacy transcript of it: a
file that cannot be looked at is not a missing one, so an error keeps the attachments. That it was deleted is likely,
not known, so the request says what was looked for and how many chats were found. When not one chat file is found, the
folder is more likely missing than every chat deleted, so nothing is reported then. A server that never had older
transcripts has no folder for them, and that cannot be told from storage that is away: the request says when the folder
is missing, and a folder that was there for the request and is missing at the removal keeps every file.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Callable, Dict, List, NamedTuple

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.store_authority import legacy_conversation_transcripts_dir
from chat_history.legacy_transcripts import legacy_transcript_file
from conversation_file_cleanup import content_differs

logger = get_logger(__name__)

# Every chat that has the file: the one it was uploaded to, and those it is linked to; and whether a link is so new
# that its chat may not be written yet.
_USED_BY = """
    SELECT cf.file_id, cf.original_filename AS name, cf.file_size AS size, cf.file_hash AS hash, cf.is_deleted,
           cf.file_path, cf.session_id,
           (SELECT json_group_array(sfa.session_id) FROM session_file_associations sfa
            WHERE sfa.file_id = cf.file_id) AS linked,
           EXISTS (SELECT 1 FROM session_file_associations fresh
            WHERE fresh.file_id = cf.file_id AND datetime(fresh.associated_at) > datetime('now', :age)) AS newly_linked
    FROM conversation_files cf
"""
_IN_USE_SQL = (
    f"{_USED_BY} "
    "WHERE cf.is_deleted = 0 AND datetime(cf.uploaded_at) <= datetime('now', :age) AND NOT newly_linked "
    "ORDER BY cf.uploaded_at, cf.file_id"
)
_ONE_SQL = f"{_USED_BY} WHERE cf.file_id = :file_id"

#: What a request records about the folder of older transcripts.
TRANSCRIPTS_PRESENT = "present"
TRANSCRIPTS_MISSING = "missing"


class GoneChatFiles(NamedTuple):
    """The files in use without a chat (``file_id``, ``name``, ``size``, ``hash``, ``session_id``), and what was
    looked at."""

    files: List[Dict[str, Any]]
    chats: int = 0  # chats that files name
    chats_found: int = 0
    transcripts: str = TRANSCRIPTS_PRESENT


def min_age_seconds() -> int:
    """How long a file must be stored before its chat is looked for: a new chat may not be written yet."""
    return max(0, int(env("AUTOBOT_CONVERSATION_FILE_GONE_CHAT_MIN_AGE_SECONDS")))


def _age() -> str:
    return f"-{min_age_seconds()} seconds"


def _chats_of(row) -> set[str]:
    return {row["session_id"], *json.loads(row["linked"])}


class _Folders(NamedTuple):
    """The file names in the two folders a chat can be in; no transcripts when that folder does not exist."""

    chats: frozenset[str]
    transcripts: frozenset[str] | None


def _names(directory: str) -> frozenset[str] | None:
    """What the folder holds, None when there is no such folder. Every other error is raised."""
    try:
        return frozenset(os.listdir(directory))
    except FileNotFoundError:
        return None


def _is_chat_file(name: str) -> bool:
    """Either of the two names a chat file can have: ``<id>_chat.json``, or the older ``chat_<id>.json``."""
    return name.endswith("_chat.json") or (name.startswith("chat_") and name.endswith(".json"))


def _read_folders(directory: str) -> _Folders | None:
    """Both folders, or None when there is not one chat file. Raises ``OSError`` for a folder that cannot be read."""
    chats = _names(directory) or frozenset()
    if not any(map(_is_chat_file, chats)):
        return None
    return _Folders(chats, _names(str(legacy_conversation_transcripts_dir())))


async def _chat_exists(chats, folders: _Folders, session_id: str) -> bool:
    """Whether the chat has a chat file or a transcript; also True for an id that cannot be looked up."""
    try:
        if await chats.session_exists(session_id):
            return True
        if await asyncio.to_thread(legacy_transcript_file, session_id) is not None:
            return True
    except ValueError:
        logger.warning("The id %r of a chat with attachments cannot be looked up; its files stay", session_id)
        return True
    # Both lookups also say no for a file they cannot look at. Its name in the folder says that it is there.
    chat_files = {f"{session_id}_chat.json", f"chat_{session_id}.json"}
    return bool(folders.chats & chat_files) or f"{session_id}.json" in (folders.transcripts or ())


async def gone_chat_files(manager, open_chats: Callable[[], Any]) -> GoneChatFiles:
    """The files in use whose chats are all gone. Read only.

    *open_chats* gives the chat history manager; it is called only when there are files to look up.
    """
    connection = await manager._get_async_db_connection()
    try:
        async with connection.execute(_IN_USE_SQL, {"age": _age()}) as cursor:
            rows = await cursor.fetchall()
    finally:
        await connection.close()
    if not rows:
        return GoneChatFiles([])
    chats = await asyncio.to_thread(open_chats)
    folders = await asyncio.to_thread(_read_folders, chats.chats_directory())
    if folders is None:
        logger.warning("No chat file was found, so no attachment is reported as left behind")
        return GoneChatFiles([])
    used = {session_id for row in rows for session_id in _chats_of(row)}
    there = {session_id for session_id in used if await _chat_exists(chats, folders, session_id)}
    gone = [row for row in rows if not _chats_of(row) & there]
    files = [{key: row[key] for key in ("file_id", "name", "size", "hash", "session_id")} for row in gone]
    transcripts = TRANSCRIPTS_MISSING if folders.transcripts is None else TRANSCRIPTS_PRESENT
    return GoneChatFiles(files, len(used), len(there), transcripts)


class RunLook(NamedTuple):
    """The folders, listed once for an approval run; *reason* says why nothing is removed in this run."""

    folders: _Folders | None
    reason: str | None = None


async def look_for_run(chats, approved_transcripts: str) -> RunLook:
    """List both folders for a run; *approved_transcripts* is what the request said about the older ones."""
    try:
        folders = await asyncio.to_thread(_read_folders, chats.chats_directory())
    except OSError as exc:
        logger.warning("The chats cannot be looked up, so no attachment is removed: %s", type(exc).__name__)
        return RunLook(None, "the chats cannot be looked up at the moment")
    if folders is None:
        return RunLook(None, "no chat file can be found at the moment")
    if folders.transcripts is None and approved_transcripts != TRANSCRIPTS_MISSING:
        return RunLook(None, "the folder of older transcripts is missing now")
    return RunLook(folders)


def _folder_gone(directory: str, folders: _Folders) -> str | None:
    """Why the listing of the run cannot be relied on any more: a folder it was read from is not there."""
    names = filter(_is_chat_file, folders.chats)
    if not any(os.path.exists(os.path.join(directory, name)) for name in names):
        return "no chat file can be found at the moment"
    if folders.transcripts is not None and not os.path.isdir(legacy_conversation_transcripts_dir()):
        return "the folder of older transcripts is missing now"
    return None


async def _reason_to_keep(manager, chats, look: RunLook, row, approved_hash: str | None) -> str | None:
    """Why an approved file must stay after all, or ``None``."""
    if row is None:
        return "no such file record"
    if row["is_deleted"]:
        return "deleted since the request; its removal is asked for separately"
    if row["hash"] != approved_hash:
        return "its content was changed after the request"
    if row["newly_linked"]:
        return "a chat was given it a short time ago"
    if look.reason:
        return look.reason
    if reason := await content_differs(manager, row["file_path"], approved_hash):
        return reason
    if reason := await asyncio.to_thread(_folder_gone, chats.chats_directory(), look.folders):
        return reason
    for session_id in sorted(_chats_of(row)):
        if await _chat_exists(chats, look.folders, session_id):
            return "a chat uses it"
    return None


async def mark_gone_chat_file(manager, chats, look: RunLook, file_id: str, approved_hash: str | None) -> str | None:
    """Mark one approved file as deleted; ``None`` when that is done, else why it stays.

    *approved_hash* is that of the content the request was about. The write lock is taken before the chats are looked
    at, so no other process can link the file to one meanwhile.
    """
    async with manager._lock:
        connection = await manager._get_async_db_connection()
        try:
            await connection.execute("BEGIN IMMEDIATE")
            async with connection.execute(_ONE_SQL, {"file_id": file_id, "age": _age()}) as cursor:
                row = await cursor.fetchone()
            if reason := await _reason_to_keep(manager, chats, look, row, approved_hash):
                await connection.rollback()
                return reason
            await manager._soft_delete_file(connection, file_id)
            await connection.commit()
        finally:
            await connection.close()
    for session_id in sorted(_chats_of(row)):  # a cached list would still offer it
        await manager._invalidate_session_cache(session_id)
    return None
