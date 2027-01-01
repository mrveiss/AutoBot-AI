# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The manager methods the conversation-file routes call (#20225).

``api/conversation_files.py`` called ``upload_file``, ``get_file_info``, ``delete_file`` and
``transfer_files``, which ``ConversationFileManager`` never defined. They are thin adapters over the
manager's own storage (``add_file``, its SQLite rows, its soft delete) and write no store of their own.
A mixin in its own module because ``conversation_file_manager.py`` is at its size ceiling.
"""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List

import aiofiles
from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_audit_actor_id
from chat_history.conversation_tombstone import chat_was_deleted
from chat_history.session_lease import SessionLeaseError, SessionLeaseTimeout, session_lease
from conversation_file_quota import MAX_FILE_BYTES, UploadRefused, abandon, quota_refusal, remaining_bytes, usage

logger = get_logger(__name__)

#: The ``conversation_files`` columns a route returns, named as ``ConversationFileInfo`` names them.
#: ``uploaded_by`` is nullable in storage (agent-created files may have none); it is returned as stored.
FILE_INFO_COLUMNS = """
    cf.file_id, cf.session_id, cf.original_filename AS filename,
    cf.original_filename, cf.stored_filename, cf.file_path,
    cf.file_size AS size, cf.file_hash, cf.mime_type, cf.uploaded_at,
    cf.uploaded_by, cf.is_deleted, cf.deleted_at
"""


def file_extension(name: str) -> str | None:
    """The ONE definition of a conversation file's ``extension`` (#21402), used by upload, list and info.

    The text after the last dot of the basename, lower-cased and without the dot. ``None`` when there is
    none: no dot (``README``), only a leading dot (``.bashrc``), or nothing after it (``file.``).
    ``a.tar.gz`` is ``gz`` and ``A.TXT`` is ``txt``.
    """
    stem, dot, extension = name.replace("\\", "/").rsplit("/", 1)[-1].rpartition(".")
    return extension.lower() if dot and stem and extension else None


_GENERIC_MIME = "application/octet-stream"
# Inert types a client may declare for an extension mimetypes cannot type. Nothing script-capable (text/html,
# image/svg+xml, ...) and nothing the preview route would turn into an image: it stays metadata-only (#21403).
_DECLARABLE_MIME = frozenset(
    {"text/plain", "text/yaml", "text/x-yaml", "application/json", "application/yaml", "application/x-yaml"}
)


def resolve_mime_type(filename: str, declared: str | None = None) -> str:
    """The ONE rule for a conversation file's stored ``mime_type`` (#21403).

    The filename's extension is authoritative: it already passed the upload extension allow-list, and the
    preview and download routes branch on the stored type. The client-declared part type is untrusted input,
    so it is only the fallback when the extension maps to no type, and only if (parameters dropped,
    lower-cased) it is in ``_DECLARABLE_MIME``. Anything else is ``application/octet-stream``.
    """
    guessed = mimetypes.guess_type(filename)[0]
    if guessed:
        return guessed
    candidate = (declared or "").split(";", 1)[0].strip().lower()
    return candidate if candidate in _DECLARABLE_MIME else _GENERIC_MIME


#: ``source_delete_error`` of a move that kept its source.
SOURCE_CHANGED = (
    "The file changed or could not be read again after it was sent, so the original was kept. "
    "The earlier version is at the destination."
)


_CHAT_GONE = "The chat was deleted, so the file was not stored."
_CHAT_BUSY = "The chat is being changed, so the file was not stored. Try again shortly."


class SourceChanged(RuntimeError):
    """A moved file no longer holds the bytes that were sent."""


def _sha256_on_disk(path: str) -> str | None:
    """SHA-256 of the stored bytes; ``None`` when they cannot be read."""
    try:
        with open(path, "rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError as exc:
        logger.warning("Could not read %s to compare it: %s", path, type(exc).__name__)
        return None


def with_extension(row: Dict[str, Any]) -> Dict[str, Any]:
    """*row* (a ``FILE_INFO_COLUMNS`` row, or an upload result) with ``extension`` set from its ``filename``."""
    return {**row, "extension": file_extension(row["filename"])}


class ConversationFileRouteApi:
    """Route-facing methods, mixed into ``ConversationFileManager`` (uses its connection, lock, cache)."""

    MAX_FILE_SIZE = MAX_FILE_BYTES  # bytes of one stored file

    async def hash_content(self, content: bytes) -> str:
        """SHA-256 of *content* (``_compute_file_hash``) in a worker thread: up to 50 MiB must not stall the loop."""
        return await asyncio.to_thread(self._compute_file_hash, content)

    @asynccontextmanager
    async def _storing_into(self, session_id: str) -> AsyncIterator[None]:
        """The chat's lease, then this manager's lock: nothing is stored into a chat that is being deleted.

        A delete holds the lease from its first look at the files to its end. A chat with no stored record yet
        carries no delete marker, so a new chat's first file passes. The order is always lease, then lock.
        """
        try:
            async with session_lease(session_id, "store_file"):
                if await chat_was_deleted(session_id):
                    raise HTTPException(status_code=404, detail=_CHAT_GONE)
                async with self._lock:
                    yield
        except SessionLeaseError as exc:
            status = 409 if isinstance(exc, SessionLeaseTimeout) else 503
            raise HTTPException(status_code=status, detail=_CHAT_BUSY) from exc

    async def upload_file(
        self,
        session_id: str,
        filename: str,
        content: bytes,
        user_id: str | None,
        description: str | None = None,
        file_hash: str | None = None,
        content_type: str | None = None,
        quota_owner: str | None = None,
    ) -> Dict[str, Any]:
        """Store an uploaded file via ``add_file`` and return it shaped as ``ConversationFileInfo``.

        *file_hash* is the content's SHA-256 when the caller already has it; hashed once here (off the loop) if not.
        *content_type* is the part type the client declared; ``resolve_mime_type`` decides how far it is trusted.
        *user_id* is recorded as the writer; *quota_owner* is who the bytes are charged to (default: the writer).
        """
        file_hash = file_hash or await self.hash_content(content)
        mime_type = resolve_mime_type(filename, content_type)
        stored = await self.add_file(
            session_id,
            content,
            filename,
            mime_type=mime_type,
            uploaded_by=user_id,
            quota_owner=quota_owner,
            metadata={"description": description} if description else None,
            file_hash=file_hash,
        )
        return with_extension({**stored, "filename": filename, "size": stored["file_size"]})

    async def copy_file(
        self,
        session_id: str,
        file_id: str,
        new_filename: str | None = None,
        uploaded_by: str | None = None,
        quota_owner: str | None = None,
    ) -> Dict[str, Any]:
        """A file of its own holding the source's bytes, named 'Copy of {original}' unless *new_filename* (#24161).

        It does not dedupe, so *quota_owner* pays for the bytes and is refused over quota as for an upload.
        """
        async with self._storing_into(session_id):
            connection = await self._get_async_db_connection()
            try:
                row, content = await self._read_source(connection, session_id, file_id)
                info = self._prepare_file_info(
                    session_id,
                    content,
                    new_filename or f"Copy of {row['original_filename']}",
                    mime_type=row["mime_type"],
                    uploaded_by=uploaded_by,
                    quota_owner=quota_owner,
                    file_hash=await self.hash_content(content),
                )
                copied = await self._store_copy(connection, info, content)
            finally:
                await connection.close()
        source = {"session_id": session_id, "copied_from": file_id}
        await self._log_access(info.file_id, "reference", uploaded_by, source)
        return copied

    async def _read_source(self, connection, session_id: str, file_id: str) -> tuple[Any, bytes]:
        """The row and the stored bytes of one of the session's files; raises when either is gone."""
        row = await self._lookup_session_file(connection, session_id, file_id)
        if not await asyncio.to_thread(Path(row["file_path"]).exists):
            raise RuntimeError("Source file not found on disk")
        async with aiofiles.open(row["file_path"], "rb") as handle:
            return row, await handle.read()

    async def _store_copy(self, connection, info, content: bytes) -> Dict[str, Any]:
        """``_store_new_file``, leaving no row and no bytes behind when it fails, is refused or is cancelled."""
        try:
            return await self._store_new_file(connection, info, content)
        except BaseException:
            await abandon(connection, info.file_path)
            raise

    async def remaining_upload_quota(self, user_id: str | None) -> int:
        """Bytes *user_id* may still store; deleted files awaiting human-approved removal count (#20217)."""
        connection = await self._get_async_db_connection()
        try:
            return await remaining_bytes(connection, user_id)
        finally:
            await connection.close()

    async def upload_quota_refusal(self, user_id: str | None) -> UploadRefused:
        """The 413 for *user_id* out of room: live bytes and bytes awaiting human-approved removal, apart."""
        connection = await self._get_async_db_connection()
        try:
            held = await usage(connection, user_id)
        finally:
            await connection.close()
        return quota_refusal(held["live"], held["pending_removal"])

    async def largest_live_session_file(self, session_id: str) -> int:
        """Size of the biggest live file this session holds: a re-upload can only dedupe against a file that size."""
        connection = await self._get_async_db_connection()
        try:
            async with connection.execute(
                "SELECT COALESCE(MAX(file_size), 0) FROM conversation_files WHERE session_id = ? AND is_deleted = 0",
                (session_id,),
            ) as cursor:
                return (await cursor.fetchone())[0]
        finally:
            await connection.close()

    async def would_deduplicate(self, session_id: str, content: bytes, file_hash: str | None = None) -> bool:
        """True when ``add_file`` would store nothing new for *content*: this session already holds identical bytes."""
        file_hash = file_hash or await self.hash_content(content)
        connection = await self._get_async_db_connection()
        try:
            existing = await self._check_existing_file(connection, session_id, file_hash)
        finally:
            await connection.close()
        return existing is not None

    async def get_file_info(self, session_id: str, file_id: str) -> Dict[str, Any] | None:
        """The live file ``file_id`` of ``session_id`` as a ``ConversationFileInfo`` dict, else ``None``."""
        connection = await self._get_async_db_connection()
        try:
            async with connection.execute(
                f"""
                SELECT {FILE_INFO_COLUMNS}
                FROM conversation_files cf
                JOIN session_file_associations sfa ON cf.file_id = sfa.file_id
                WHERE cf.file_id = ? AND sfa.session_id = ? AND cf.is_deleted = 0
                LIMIT 1
                """,  # nosec B608  # FILE_INFO_COLUMNS is a hardcoded constant
                (file_id, session_id),
            ) as cursor:
                row = await cursor.fetchone()
            return with_extension(dict(row)) if row else None
        finally:
            await connection.close()

    async def _release_session_file(self, connection, session_id: str, file_id: str) -> None:
        """Drop this session's link to the file; soft-delete the file only if no session still links it."""
        await connection.execute(
            "DELETE FROM session_file_associations WHERE session_id = ? AND file_id = ?", (session_id, file_id)
        )
        async with connection.execute(
            "SELECT 1 FROM session_file_associations WHERE file_id = ? LIMIT 1", (file_id,)
        ) as cursor:
            still_linked = await cursor.fetchone()
        if not still_linked:
            await self._soft_delete_file(connection, file_id)

    async def _release_shared_files(self, connection, session_id: str) -> tuple[List, int]:
        """Drop the session's links to files others use too; its other files, and how many links went (#24033).

        Takes the write lock before it looks, until the caller commits: another process cannot attach one of the
        files in between.
        """
        await connection.execute("BEGIN IMMEDIATE")
        files = await self._get_session_file_ids(connection, session_id)
        async with connection.execute(
            """
            SELECT DISTINCT mine.file_id FROM session_file_associations mine
            JOIN session_file_associations others ON others.file_id = mine.file_id
            WHERE mine.session_id = ? AND others.session_id != ?
            """,
            (session_id, session_id),
        ) as cursor:
            shared = {row["file_id"] for row in await cursor.fetchall()} & {row["file_id"] for row in files}
        for file_id in shared:
            await self._release_session_file(connection, session_id, file_id)
        return [row for row in files if row["file_id"] not in shared], len(shared)

    async def _release_if_unchanged(self, connection, session_id: str, file_id: str, sha256: str | None) -> bool:
        """Release and commit one file; False when the session holds no such file."""
        if sha256:
            await connection.execute("BEGIN IMMEDIATE")  # holds off an edit, from any worker, until commit
        try:
            row = await self._lookup_session_file(connection, session_id, file_id)
        except RuntimeError:
            return False
        if sha256 and await asyncio.to_thread(_sha256_on_disk, row["file_path"]) != sha256:
            raise SourceChanged(file_id)
        await self._release_session_file(connection, session_id, file_id)
        await connection.commit()
        return True

    async def delete_file(
        self, session_id: str, file_id: str, user_id: str | None = None, only_if_sha256: str | None = None
    ) -> bool:
        """Remove one file from a session; soft-delete it only when no other session still links it.

        With *only_if_sha256*, raise ``SourceChanged`` and remove nothing unless the file still holds those bytes.
        """
        async with self._lock:
            connection = await self._get_async_db_connection()
            try:
                if not await self._release_if_unchanged(connection, session_id, file_id, only_if_sha256):
                    return False
            except Exception:
                await connection.rollback()
                raise
            finally:
                await connection.close()
        await self._invalidate_session_cache(session_id)
        await self._log_access(file_id, "delete", user_id, {"session_id": session_id})
        from services.conversation_file_cleanup_proposals import propose_due_cleanups_logged

        await propose_due_cleanups_logged(self)  # proposes only; removal waits for a human (#20234)
        return True

    async def session_file_names(self, session_id: str) -> Dict[str, str]:
        """``file_id`` to name for every live file of the session; a database error raises, never "no files"."""
        connection = await self._get_async_db_connection()
        try:
            rows = await self._get_session_file_ids(connection, session_id)
        finally:
            await connection.close()
        return {row["file_id"]: row["original_filename"] for row in rows}

    async def transfer_session_files(
        self,
        session_id: str,
        destination: str,
        target_path: str | None = None,
        tags: List[str] | None = None,
        copy: bool = False,
        principal: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """``transfer_files`` for every live file of the session; each entry also carries the file's ``filename``."""
        names = await self.session_file_names(session_id)
        result = await self.transfer_files(
            session_id, list(names), destination, target_path, copy, tags, principal=principal
        )
        for entry in (*result["transferred_files"], *result["failed_files"]):
            entry["filename"] = names[entry["file_id"]]
        return result

    async def transfer_files(
        self,
        session_id: str,
        file_ids: List[str],
        destination: str,
        target_path: str | None = None,
        copy: bool = False,
        tags: List[str] | None = None,
        user_id: str | None = None,
        principal: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """Send files to the knowledge base or the shared file root; a move also removes the source.

        ``principal`` is the verified caller: it names the user and owns a KB fact in the id the read side
        compares, and the whole transfer runs in its caller write scope (#20233).
        """
        from knowledge.search_filters import extract_user_context_from_request
        from knowledge.write_scope import caller_write_scope_for

        owner_id = extract_user_context_from_request(principal)[0] if principal else None
        user_id = user_id or resolve_audit_actor_id(principal)
        with caller_write_scope_for(principal):
            return await self._transfer_each(
                session_id, file_ids, destination, target_path, copy, tags, user_id, owner_id
            )

    async def _transfer_each(
        self, session_id, file_ids, destination, target_path, copy, tags, user_id, owner_id
    ) -> Dict[str, Any]:
        from conversation_file_transfer import transfer_one

        done: List[Dict[str, str]] = []
        failed: List[Dict[str, str]] = []
        for file_id in file_ids:
            try:
                info = await self.get_file_info(session_id, file_id)
                if info is None:
                    raise LookupError("File not found in this conversation")
                entry = await transfer_one(info, destination, target_path, tags, user_id, owner_id)
            except Exception as exc:  # one file failing must not abort the rest of the batch
                logger.warning("Transfer of %s failed: %s", file_id, exc)
                failed.append({"file_id": file_id, "error": str(exc)})
                continue
            sent_sha256 = entry.pop("sent_sha256")
            if not copy:
                await self._remove_moved_source(session_id, file_id, user_id, sent_sha256, entry)
            done.append(entry)
        return {
            "transferred_files": done,
            "failed_files": failed,
            "total_transferred": len(done),
            "total_failed": len(failed),
        }

    async def _remove_moved_source(
        self, session_id: str, file_id: str, user_id: str | None, sent_sha256: str, entry: Dict[str, str]
    ) -> None:
        """Remove a moved file's source. The copy exists, so a failure here never un-reports the transfer.

        It is recorded on the transferred entry as ``source_delete_error`` and nothing is rolled back: undoing
        the destination would delete data that is correct and may already be in use there.
        """
        try:
            await self.delete_file(session_id, file_id, user_id, only_if_sha256=sent_sha256)
        except SourceChanged:
            logger.info("Transferred %s; its source changed since, so it is kept", file_id)
            entry["source_delete_error"] = SOURCE_CHANGED
        except Exception as exc:
            logger.warning("Transferred %s but could not remove its source: %s", file_id, exc)
            entry["source_delete_error"] = str(exc)
