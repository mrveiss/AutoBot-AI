# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Chat History Session Listing Mixin - Session listing operations.

Provides session listing functionality:
- Full session listing with metadata
- Fast session listing using file metadata only
- Orphaned terminal file detection and recovery

Issue #718: Uses dedicated thread pool for file I/O to prevent blocking
when the main asyncio thread pool is saturated by indexing operations.
"""

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List

import aiofiles

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.path_validator import validate_relative_path
from chat_history.file_io import run_in_chat_io_executor
from chat_history.manager_interface import ChatManagerInterface
from chat_history.message_times import parse_message_timestamp
from chat_history.session_lease import LeaseBudget, SessionLeaseTimeout, session_lease

logger = get_logger(__name__)


def _iso_utc(value: Any) -> str | None:
    """A stored timestamp as UTC ISO text, read by the one convention for stored times; None when unusable.

    ``parse_message_timestamp`` (message_times.py) owns it: ISO text per ``parse_utc_iso``, and the legacy
    ``%Y-%m-%d %H:%M:%S`` text that ``created_time`` is written in as the server's local time. A value whose
    UTC conversion leaves the datetime range (``OverflowError``) is unusable, not a failure of the listing.
    """
    try:
        parsed = parse_message_timestamp(value)
        return parsed.astimezone(timezone.utc).isoformat() if parsed else None
    except (OverflowError, ValueError, OSError):
        return None


def _stored_created_time(chat_data: Dict[str, Any]) -> str | None:
    """A session's creation time from its own stored data (#21940).

    The session file is the system of record: its ``created_time``, else the earliest message timestamp.
    """
    stored = _iso_utc(chat_data.get("created_time"))
    if stored:
        return stored
    messages = chat_data.get("messages")
    stamps = (
        [_iso_utc(m.get("timestamp")) for m in messages if isinstance(m, dict)] if isinstance(messages, list) else []
    )
    return min((t for t in stamps if t), default=None)


def _resolve_created_time(stored: str | None, stat: os.stat_result) -> str:
    """The one place a listed ``createdAt`` is decided (#21940).

    Stored value first; filesystem time only as a last resort, and never ``st_ctime``, which every
    update that rewrites or chowns the file resets to the deploy moment. Birth time where the platform
    has it, else the last-modified time.
    """
    if stored:
        return stored
    fs_time = getattr(stat, "st_birthtime", None) or stat.st_mtime
    return datetime.fromtimestamp(fs_time, tz=timezone.utc).isoformat()


def _extract_chat_id_from_filename(filename: str) -> str | None:
    """Extract chat ID from filename (Issue #315: extracted).

    Args:
        filename: Chat filename to parse

    Returns:
        Chat ID string or None if not a valid chat file
    """
    if filename.endswith("_chat.json"):  # the current naming first: an id may begin with "chat_" itself
        return filename.removesuffix("_chat.json")
    if filename.startswith("chat_") and filename.endswith(".json"):
        return filename.removeprefix("chat_").removesuffix(".json")
    return None


def _one_file_per_chat(filenames: List[str]) -> List[tuple[str, str]]:
    """``(chat id, filename)`` for each stored chat, once.

    Saving a chat of the old naming writes ``<id>_chat.json`` and leaves ``chat_<id>.json`` in place. The current
    file is the chat, as it is for ``SessionMixin``'s loading: the old one may name another title or no company.
    """
    chosen: Dict[str, str] = {}
    for filename in sorted(filenames, key=lambda name: not name.endswith("_chat.json")):
        chat_id = _extract_chat_id_from_filename(filename)
        if chat_id:
            chosen.setdefault(chat_id, filename)
    return list(chosen.items())


def _extract_session_scope(chat_data: Dict[str, Any]) -> tuple[str, str]:
    """Pull the tenancy-scoping fields out of a session's stored metadata (#12685).

    ``company_id`` and ``session_kind`` are written into ``metadata`` at session
    creation time (see ``api/chat_sessions.create_session``) — the structural
    replacement for parsing the display title ("CEO · <company_id>") that let
    every company's agent conversations pile into one unscoped list. Sessions
    created before this fix carry neither field; they are deliberately left as
    ``("", "user")`` rather than reclassified, so they keep appearing in the
    general list exactly as they did before (no data loss, no silent re-scoping
    — see #12685's migration note).

    Returns:
        (company_id, session_kind) — empty string / "user" when absent.
    """
    metadata = chat_data.get("metadata") or {}
    if not isinstance(metadata, dict):
        return "", "user"
    company_id = metadata.get("company_id") or ""
    session_kind = metadata.get("session_kind") or "user"
    return str(company_id), str(session_kind)


def _generate_chat_name(chat_id: str) -> str:
    """Generate a display name for a chat (Issue #315: extracted).

    Args:
        chat_id: The chat's unique identifier

    Returns:
        Human-readable chat name
    """
    if chat_id.startswith("chat-") and len(chat_id) > 15:
        return f"Chat {chat_id[-8:]}"
    if len(chat_id) >= 8:
        return f"Chat {chat_id[:8]}"
    return f"Chat {chat_id}"


class SessionListingMixin(ChatManagerInterface):
    """
    Mixin providing session listing operations for chat history.

    What it uses from the other parts is declared in ``ChatManagerInterface``.
    """

    async def _process_chat_file_for_listing(
        self, chat_path: str, chat_id: str, filename: str
    ) -> Dict[str, Any] | None:
        """Process a single chat file and extract session metadata. Issue #620.

        Args:
            chat_path: Full path to the chat file
            chat_id: The chat identifier
            filename: Filename for error logging

        Returns:
            Session dict or None on error
        """
        try:
            async with aiofiles.open(chat_path, "r", encoding="utf-8") as f:
                file_content = await f.read()
                chat_data = self._decrypt_data(file_content)
                company_id, session_kind = _extract_session_scope(chat_data)

                return {
                    "chatId": chat_id,
                    "name": chat_data.get("name", ""),
                    "messageCount": len(chat_data.get("messages") or []),
                    "createdTime": chat_data.get("created_time", ""),
                    "lastModified": chat_data.get("last_modified", ""),
                    # #12685: first-class tenancy scoping, not a title parse.
                    "companyId": company_id,
                    "sessionKind": session_kind,
                }
        except Exception as e:
            logger.error("Error reading chat file %s: %s", filename, str(e))
            return None

    async def list_sessions(self) -> List[Dict[str, Any]]:
        """List available chat sessions with their metadata."""
        try:
            sessions: List[Dict[str, Any]] = []
            chats_directory = self._get_chats_directory()

            # Reading a list deletes nothing: old files are cleaned up on save (``_handle_periodic_cleanup``).
            await self._ensure_chats_directory_exists(chats_directory)

            filenames = await run_in_chat_io_executor(os.listdir, chats_directory)
            for chat_id, filename in _one_file_per_chat(filenames):
                chat_path = os.path.join(chats_directory, filename)
                session = await self._process_chat_file_for_listing(chat_path, chat_id, filename)
                if session:
                    sessions.append(session)

            # As text: one file with a null or a number here must not empty the whole list.
            sessions.sort(key=lambda x: str(x.get("lastModified") or ""), reverse=True)
            return sessions

        except Exception as e:
            logger.error("Error listing chat sessions: %s", str(e))
            return []

    async def list_session_ids(self) -> List[Dict[str, Any]]:
        """Read only: one ``{"chatId": id}`` per chat file, whether or not it can be read (#20030).

        Unlike :meth:`list_sessions` this never creates the chats directory, and does not drop a file whose
        content cannot be decrypted: the caller learns that from ``get_session_owner``. An absent directory lists
        nothing. Neither of them runs the old-file cleanup: a report must not delete conversations.
        """
        chats_directory = self._get_chats_directory()
        if not await run_in_chat_io_executor(os.path.isdir, chats_directory):
            return []
        filenames = await run_in_chat_io_executor(os.listdir, chats_directory)
        return [{"chatId": chat_id} for chat_id in sorted(chat_id for chat_id, _ in _one_file_per_chat(filenames))]

    async def list_terminal_log_ids(self) -> set:
        """Read only: ids that have a terminal log, which :meth:`list_sessions_fast` turns into chats (#13840)."""
        chats_directory = self._get_chats_directory()
        filenames = await run_in_chat_io_executor(os.listdir, chats_directory)
        return {session_id for name in filenames if (session_id := self._extract_session_id_from_terminal_file(name))}

    async def _read_chat_file_metadata(self, chat_path: str) -> tuple[str | None, int, str, str, str | None]:
        """Read chat name, message count, tenancy scope and stored created time from file.

        Issue #315: extracted. Issue #12685: also returns (company_id,
        session_kind) so the fast listing path used by the default
        ``GET /api/chat/sessions`` can filter agent/company conversations out
        without a second, decrypting read.

        Prefers ``self._decrypt_data`` (the same method the slow ``list_sessions``
        path uses) over a raw ``json.loads`` so the scoping fields are readable
        on installs with encryption enabled — the file is read into memory
        either way, so this costs nothing extra. Falls back to ``json.loads``
        when the mixed-in manager does not provide ``_decrypt_data`` (e.g. a
        minimal ``SessionListingMixin``-only manager in tests), preserving the
        prior raw-JSON behaviour for that case exactly.

        Args:
            chat_path: Path to chat JSON file

        Returns:
            Tuple of (chat_name or None, message_count, company_id, session_kind, stored created time or None)
        """
        try:
            async with aiofiles.open(chat_path, "r", encoding="utf-8") as f:
                content = await f.read()
                decrypt = getattr(self, "_decrypt_data", None)
                chat_data = decrypt(content) if decrypt else json.loads(content)
                chat_name = (chat_data.get("name", "") or "").strip() or None
                messages = chat_data.get("messages", [])
                message_count = len(messages) if isinstance(messages, list) else 0
                company_id, session_kind = _extract_session_scope(chat_data)
                return chat_name, message_count, company_id, session_kind, _stored_created_time(chat_data)
        except Exception as read_err:
            logger.debug("Could not read chat file content: %s", read_err)
            return None, 0, "", "user", None

    async def _build_session_entry(self, chat_id: str, chat_path: str, filename: str) -> Dict[str, Any] | None:
        """Build a session entry from file metadata (Issue #315: extracted).

        Args:
            chat_id: Chat identifier
            chat_path: Full path to chat file
            filename: Filename for error logging

        Returns:
            Session dict or None on error
        """
        try:
            stat = await run_in_chat_io_executor(os.stat, chat_path)
            last_modified = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
            file_size = stat.st_size

            chat_name, message_count, company_id, session_kind, stored_created = await self._read_chat_file_metadata(
                chat_path
            )
            created_time = _resolve_created_time(stored_created, stat)
            if not chat_name:
                chat_name = _generate_chat_name(chat_id)

            return {
                "id": chat_id,
                "chatId": chat_id,
                "title": chat_name,
                "name": chat_name,
                "messages": [],
                "messageCount": message_count,
                "createdAt": created_time,
                "createdTime": created_time,
                "updatedAt": last_modified,
                "lastModified": last_modified,
                # #13856: the ISO fields above carry an explicit ``+00:00``
                # offset (the canonical form of autobot_shared.time_utils). They
                # were naive LOCAL time until #13856, which made them ambiguous
                # across a DST fallback and wrong by the host offset for every
                # parse_utc_iso consumer.
                # #13948: the raw mtime stays the ordering key regardless — a
                # number needs no parser and cannot drift in format.
                "updatedAtEpoch": stat.st_mtime,
                "isActive": False,
                "fileSize": file_size,
                "fast_mode": True,
                # #12685: first-class tenancy scoping, not a title parse. Empty
                # companyId / sessionKind == "user" means an ordinary human
                # session (or a legacy one predating this fix — see the
                # migration note on _extract_session_scope).
                "companyId": company_id,
                "sessionKind": session_kind,
            }
        except Exception as e:
            # #14248: loud and excluded, matching the malformed-timestamp precedent
            # in skill_distillation_scheduler.py — the session id is named
            # explicitly (not just the filename) so this is grep-able, and the
            # wording deliberately differs from "Chat session %s not found" (used
            # when no file exists at all) so an operator can tell "unreadable"
            # from "never existed" at a glance.
            logger.error(
                "Chat session %s exists (%s) but its file stats could not be read — "
                "excluded from this listing pass: %s",
                chat_id,
                filename,
                e,
            )
            return None

    async def list_sessions_fast(self) -> List[Dict[str, Any]]:
        """Fast listing of chat sessions using file metadata only (no decryption).

        Issue #315: Refactored to use helper methods for reduced nesting.
        """
        try:
            sessions: List[Dict[str, Any]] = []
            chats_directory = self._get_chats_directory()

            # Ensure chats directory exists
            dir_exists = await run_in_chat_io_executor(os.path.exists, chats_directory)
            if not dir_exists:
                await run_in_chat_io_executor(os.makedirs, chats_directory, exist_ok=True)
                return sessions

            # Process each chat file
            filenames = await run_in_chat_io_executor(os.listdir, chats_directory)
            for chat_id, filename in _one_file_per_chat(filenames):
                chat_path = os.path.join(chats_directory, filename)
                session = await self._build_session_entry(chat_id, chat_path, filename)
                if session:
                    sessions.append(session)

            # Detect orphaned terminal files and auto-create chat sessions
            existing_chat_ids = {session["id"] for session in sessions}
            sessions = await self._recover_orphaned_terminal_sessions(chats_directory, existing_chat_ids, sessions)

            # Sort by last modified time (most recent first)
            sessions.sort(key=lambda x: x.get("lastModified", ""), reverse=True)
            return sessions

        except Exception as e:
            logger.error("Error listing chat sessions (fast mode): %s", str(e))
            return []

    def _extract_session_id_from_terminal_file(self, filename: str) -> str | None:
        """Extract session ID from terminal file (Issue #315: extracted).

        Args:
            filename: Terminal filename to parse

        Returns:
            Session ID or None if not a terminal file
        """
        if filename.endswith("_terminal.log"):
            return filename.replace("_terminal.log", "")
        if filename.endswith("_terminal_transcript.txt"):
            return filename.replace("_terminal_transcript.txt", "")
        return None

    def _build_empty_chat_data(self, session_id: str, filename: str) -> Dict[str, Any]:
        """Build empty chat data structure for orphaned terminal. Issue #620.

        Args:
            session_id: Session identifier
            filename: Source terminal filename

        Returns:
            Empty chat data dictionary
        """
        return {
            "id": session_id,
            "name": f"Terminal Session {session_id[:8]}",
            "messages": [],
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
            "metadata": {
                "auto_created": True,
                "reason": "orphaned_terminal_files",
                "source": f"Found {filename}",
            },
        }

    def _build_orphaned_session_dict(self, session_id: str, stat: os.stat_result) -> Dict[str, Any]:
        """Build session dictionary from stat result for orphaned session. Issue #620.

        Args:
            session_id: Session identifier
            stat: File stat result

        Returns:
            Session dictionary with all metadata
        """
        created_time = _resolve_created_time(None, stat)
        last_modified = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
        session_name = f"Terminal Session {session_id[:8]}"

        return {
            "id": session_id,
            "chatId": session_id,
            "title": session_name,
            "name": session_name,
            "messages": [],
            "messageCount": 0,
            "createdAt": created_time,
            "createdTime": created_time,
            "updatedAt": last_modified,
            "lastModified": last_modified,
            "updatedAtEpoch": stat.st_mtime,  # #13948/#13856, as above
            "isActive": False,
            "fileSize": stat.st_size,
            "fast_mode": True,
            "auto_created": True,
        }

    async def _create_orphaned_session(
        self, session_id: str, filename: str, chats_directory: str, wait_s: float | None = None
    ) -> Dict[str, Any] | None:
        """Create a chat session for orphaned terminal file (Issue #315: extracted).

        Args:
            session_id: Session identifier
            filename: Source terminal filename
            chats_directory: Path to chats directory
            wait_s: Longest to wait for the session lease (None: the full bound)

        Returns:
            Session dict or None on error
        """
        chat_file = str(validate_relative_path(f"{session_id}_chat.json", chats_directory))

        # #20862: checked again under the session lease, so a save that created the file in between is never truncated.
        async with session_lease(session_id, "orphan_import", wait_s) as lease:
            if await run_in_chat_io_executor(os.path.exists, chat_file):
                return None
            empty_chat = self._build_empty_chat_data(session_id, filename)
            await lease.begin(0)
            await lease.fence(empty_chat, 0)
            await self._write_session_to_storage(chat_file, empty_chat, before_replace=lease.verify)

        stat = await run_in_chat_io_executor(os.stat, chat_file)
        logger.info(
            "Auto-created chat session for orphaned terminal file: %s (from %s)",
            session_id,
            filename,
        )

        return self._build_orphaned_session_dict(session_id, stat)

    async def _recover_orphaned_terminal_sessions(
        self,
        chats_directory: str,
        existing_chat_ids: set,
        sessions: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Detect and recover orphaned terminal files by creating chat sessions.

        Issue #315: Refactored to use helper methods for reduced nesting.
        """
        orphaned_sessions_created = 0
        budget = LeaseBudget()  # a listing never waits long for an orphan: the next listing retries the skipped ones

        try:
            orphan_filenames = await run_in_chat_io_executor(os.listdir, chats_directory)

            for filename in orphan_filenames:
                session_id = self._extract_session_id_from_terminal_file(filename)
                if not session_id or session_id in existing_chat_ids:
                    continue
                if budget.spent:
                    logger.info("Orphan recovery: lease wait budget spent; the rest wait for the next listing")
                    break

                try:
                    session = await self._create_orphaned_session(
                        session_id, filename, chats_directory, budget.wait_s()
                    )
                    if session:
                        existing_chat_ids.add(session_id)
                        sessions.append(session)
                        orphaned_sessions_created += 1
                except SessionLeaseTimeout:
                    logger.info("Orphan recovery: session %s is busy; left for the next listing", session_id)
                except Exception as create_err:
                    logger.error(
                        "Failed to auto-create chat session for orphaned %s: %s",
                        filename,
                        create_err,
                    )

            if orphaned_sessions_created > 0:
                logger.info(
                    "✅ Auto-created %s chat sessions for orphaned terminal files",
                    orphaned_sessions_created,
                )

        except Exception as e:
            logger.error("Error recovering orphaned terminal sessions: %s", e)

        return sessions
