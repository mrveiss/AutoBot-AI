# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transcriber SQLite sidecar — all CRUD for projects, recordings, speakers, segments, notes, kb_pushes."""

import asyncio
import os
import time

import aiosqlite

from autobot_shared.logging_manager import get_logger
from autobot_shared.sqlite_connection import apply_sqlite_pragmas_async
from transcriber.db_people import PeopleStore, SpeakerStore, shown_speakers
from transcriber.db_runs import AnalysisStore, RunStore, saved_analyses
from transcriber.db_schema import MIGRATIONS, apply_schema_step, write_transaction
from transcriber.db_segments import SegmentStore, shown_notes, shown_segments
from transcriber.store_startup import hold_store_shared
from transcriber.upload_security import transcriber_data_dir, transcriber_db_path

logger = get_logger(__name__)

#: Recording columns a caller may set through :meth:`Database.update_recording_fields`.
_WRITABLE_RECORDING_FIELDS = frozenset(
    {"separation_status", "separation_reason", "expected_speakers", "failed_turns", "noise_turns"}
    | {"speech_model", "speech_model_revision", "speech_model_note", "unrecognised_turns"}
    | {"run_requested_at", "has_video", "handover", "filepath", "filename", "failure_stage", "failure_reason"}
)


#: A recording row, with whether its current version holds a transcript and how many windows separated it.
_RECORDING_ROWS = (
    "SELECT *, EXISTS(SELECT 1 FROM segments s WHERE s.recording_id=recordings.id "
    "AND s.version=recordings.transcript_version) AS has_transcript, "
    "(SELECT json_extract(r.method, '$.windows') FROM separation_runs r WHERE r.recording_id=recordings.id "
    "AND r.version=recordings.transcript_version) AS separation_windows, "
    "(SELECT json_extract(r.method, '$.requested_speakers') FROM separation_runs r WHERE r.recording_id=recordings.id "
    "AND r.version=recordings.transcript_version) AS separation_requested_speakers FROM recordings"
)


async def _shown_transcript(conn: aiosqlite.Connection, recording_id: int) -> tuple[list[dict], list[dict], list[dict]]:
    return (
        await shown_speakers(conn, recording_id, None, 0),
        await shown_segments(conn, recording_id, None, 0),
        await shown_notes(conn, recording_id, None, 0),
    )


async def _note_files(conn: aiosqlite.Connection, files: list[tuple[int, str]]) -> None:
    """List *files*, given as (recording id, path), as still to remove."""
    now = time.time()
    await conn.executemany(
        "INSERT OR REPLACE INTO files_to_remove (recording_id, path, noted_at) VALUES (?, ?, ?)",
        [(recording_id, path, now) for recording_id, path in files],
    )


class Database(AnalysisStore, RunStore, PeopleStore, SpeakerStore, SegmentStore):
    def __init__(self, path: str) -> None:
        self._path = path
        self._conn: aiosqlite.Connection | None = None

    def _db(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database.connect() has not been called")
        return self._conn

    def _write(self):
        """A transaction on a connection of its own; see :func:`transcriber.db_schema.write_transaction`."""
        return write_transaction(self._path)

    async def read_transcript(self, recording_id: int) -> tuple[list[dict], list[dict], list[dict]]:
        """``(speakers, segments, notes)`` of the shown version, all as of one moment."""
        async with write_transaction(self._path, reading=True) as conn:
            return await _shown_transcript(conn, recording_id)

    async def read_transcript_and_analyses(
        self, recording_id: int
    ) -> tuple[tuple[list[dict], list[dict], list[dict]], list[dict]]:
        """What :meth:`read_transcript` gives and the stored analyses, all as of one moment."""
        async with write_transaction(self._path, reading=True) as conn:
            return await _shown_transcript(conn, recording_id), await saved_analyses(conn, recording_id)

    async def connect(self) -> None:
        if self._conn is not None:
            return  # already connected — idempotent
        conn = await aiosqlite.connect(self._path)
        self._conn = conn
        try:
            conn.row_factory = aiosqlite.Row
            await apply_sqlite_pragmas_async(conn)  # the one canonical pragma set (#22328)
            await self._run_migrations()
        except BaseException:
            # Failed setup must not leave a half-configured connection that a retry would reuse.
            self._conn = None
            await self._close_quietly(conn)
            raise
        logger.info("Transcriber DB connected: %s", self._path)

    @staticmethod
    async def _close_quietly(conn: aiosqlite.Connection) -> None:
        """Close a failed connection without masking the setup error being re-raised."""
        try:
            await conn.close()
        except Exception:  # CancelledError (BaseException) still propagates
            logger.warning("Transcriber DB: closing failed connection raised", exc_info=True)

    async def _run_migrations(self) -> None:
        await self._db().execute(
            "CREATE TABLE IF NOT EXISTS _schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        )
        await self._db().commit()
        cur = await self._db().execute("SELECT COALESCE(MAX(version), 0) FROM _schema_migrations")
        row = await cur.fetchone()
        current: int = row[0]
        for version, sql in MIGRATIONS:
            if version > current and await apply_schema_step(self._path, version, sql):
                logger.info("Transcriber DB: applied migration %d", version)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    # ── Projects ──────────────────────────────────────────────────────────────

    async def create_project(self, name: str, description: str, user_id: str) -> int:
        cur = await self._db().execute(
            "INSERT INTO projects (name, description, user_id) VALUES (?,?,?)",
            (name, description, user_id),
        )
        await self._db().commit()
        return cur.lastrowid

    async def project_named(self, name: str, *, user_id: str) -> int:
        """The user's project called *name*, made if there is none; looked up and made under one write lock."""
        async with self._write() as conn:
            cur = await conn.execute(
                "SELECT id FROM projects WHERE user_id=? AND name=? ORDER BY id LIMIT 1", (user_id, name)
            )
            if found := await cur.fetchone():
                return found["id"]
            cur = await conn.execute(
                "INSERT INTO projects (name, description, user_id) VALUES (?,?,?)", (name, "", user_id)
            )
        return cur.lastrowid

    async def get_project(self, project_id: int) -> dict | None:
        cur = await self._db().execute("SELECT * FROM projects WHERE id=?", (project_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_projects(
        self, user_id: str, *, also_owner: str | None = None, limit: int = 200, offset: int = 0
    ) -> list[dict]:
        """Projects owned by *user_id*, plus those owned by *also_owner* when given.

        *also_owner* exists so an admin can list the rows stamped DEFAULT_USER before
        #15758 -- without it they could reach such a row by id but never find one.
        """
        if also_owner is None:
            sql = "SELECT * FROM projects WHERE user_id=? ORDER BY created_at DESC LIMIT ? OFFSET ?"
            params: tuple = (user_id, limit, offset)
        else:
            sql = "SELECT * FROM projects WHERE user_id IN (?, ?) ORDER BY created_at DESC LIMIT ? OFFSET ?"
            params = (user_id, also_owner, limit, offset)
        cur = await self._db().execute(sql, params)
        return [dict(r) for r in await cur.fetchall()]

    async def update_project(self, project_id: int, name: str, description: str) -> None:
        cur = await self._db().execute(
            "UPDATE projects SET name=?, description=? WHERE id=?",
            (name, description, project_id),
        )
        await self._db().commit()
        if cur.rowcount == 0:
            raise KeyError(f"no project with id={project_id}")

    async def delete_project(self, project_id: int) -> list[tuple[int, str]]:
        """Delete the project and its recordings; returns (id, file) of each, noted as still to remove."""
        async with self._write() as conn:
            cur = await conn.execute("SELECT id, filepath FROM recordings WHERE project_id=?", (project_id,))
            files = [(row["id"], row["filepath"]) for row in await cur.fetchall()]
            await _note_files(conn, files)
            cur = await conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
            if cur.rowcount == 0:
                raise KeyError(f"no project with id={project_id}")
        return files

    # ── Recordings ────────────────────────────────────────────────────────────

    async def create_recording(
        self,
        project_id: int,
        filename: str,
        filepath: str,
        user_id: str,
        *,
        handover: str | None = None,
        requested_language: str | None = None,
    ) -> int:
        if not os.path.isabs(filepath):
            raise ValueError(f"filepath must be absolute, got: {filepath!r}")
        async with self._write() as conn:  # its own, so a failed commit takes no other caller's write with it
            cur = await conn.execute(
                "INSERT INTO recordings (project_id, filename, filepath, user_id, handover, requested_language) "
                "VALUES (?,?,?,?,?,?)",
                (project_id, filename, filepath, user_id, handover, requested_language),
            )
        return cur.lastrowid

    async def get_recording(self, recording_id: int) -> dict | None:
        cur = await self._db().execute(f"{_RECORDING_ROWS} WHERE id=?", (recording_id,))  # nosec B608  # constant
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_recordings(self, project_id: int, *, limit: int = 200, offset: int = 0) -> list[dict]:
        cur = await self._db().execute(
            f"{_RECORDING_ROWS} WHERE project_id=? ORDER BY uploaded_at DESC LIMIT ? OFFSET ?",  # nosec B608
            (project_id, limit, offset),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def update_recording_status(
        self,
        recording_id: int,
        status: str,
        *,
        engine_used: str | None = None,
        language_detected: str | None = None,
        speaker_count: int | None = None,
        process_seconds: float | None = None,
        failure_stage: str | None = None,
        failure_reason: str | None = None,
    ) -> None:
        cur = await self._db().execute(
            """UPDATE recordings SET status=?,
               engine_used=COALESCE(?,engine_used),
               language_detected=COALESCE(?,language_detected),
               speaker_count=COALESCE(?,speaker_count),
               process_seconds=COALESCE(?,process_seconds),
               failure_stage=COALESCE(?,failure_stage),
               failure_reason=COALESCE(?,failure_reason)
               WHERE id=?""",
            (
                status,
                engine_used,
                language_detected,
                speaker_count,
                process_seconds,
                failure_stage,
                failure_reason,
                recording_id,
            ),
        )
        await self._db().commit()
        if cur.rowcount == 0:
            raise KeyError(f"no recording with id={recording_id}")

    async def update_recording_duration(self, recording_id: int, duration: float) -> None:
        """Set the audio duration for a recording after ffmpeg probe."""
        cur = await self._db().execute(
            "UPDATE recordings SET duration=? WHERE id=?",
            (duration, recording_id),
        )
        await self._db().commit()
        if cur.rowcount == 0:
            raise KeyError(f"no recording with id={recording_id}")

    async def update_recording_fields(self, recording_id: int, **fields: object) -> None:
        """Set the named recording columns (allow-listed; ``None`` clears a value)."""
        unknown = set(fields) - _WRITABLE_RECORDING_FIELDS
        if unknown or not fields:
            raise ValueError(f"not writable recording fields: {sorted(unknown)}")
        assignments = ", ".join(f"{name}=?" for name in fields)
        sql = f"UPDATE recordings SET {assignments} WHERE id=?"  # nosec B608  # names are allow-listed above
        cur = await self._db().execute(sql, (*fields.values(), recording_id))
        await self._db().commit()
        if cur.rowcount == 0:
            raise KeyError(f"no recording with id={recording_id}")

    async def delete_recording(self, recording_id: int) -> str:
        """Delete the recording; returns the file it named at that moment, noted as still to remove."""
        async with self._write() as conn:
            cur = await conn.execute("SELECT filepath FROM recordings WHERE id=?", (recording_id,))
            row = await cur.fetchone()
            if row is None:
                raise KeyError(f"no recording with id={recording_id}")
            await _note_files(conn, [(recording_id, row["filepath"])])
            await conn.execute("DELETE FROM recordings WHERE id=?", (recording_id,))
        return row["filepath"]

    # ── Files to remove ───────────────────────────────────────────────────────

    async def note_arriving_file(self, recording_id: int, path: str) -> None:
        """List a file that is about to be moved into the store, so that a killed run leaves it listed."""
        async with self._write() as conn:
            await _note_files(conn, [(recording_id, path)])
            await conn.execute("UPDATE files_to_remove SET arriving=1 WHERE path=?", (path,))

    async def file_is_arriving(self, path: str) -> bool:
        cur = await self._db().execute("SELECT 1 FROM files_to_remove WHERE path=? AND arriving=1", (path,))
        return await cur.fetchone() is not None

    async def put_back_file(self, path: str) -> None:
        """Move a listed file behind the ones not tried since."""
        async with self._write() as conn:
            await conn.execute("UPDATE files_to_remove SET noted_at=? WHERE path=?", (time.time(), path))

    async def forget_removed_file(self, path: str) -> None:
        async with self._write() as conn:
            await conn.execute("DELETE FROM files_to_remove WHERE path=?", (path,))

    async def files_to_remove(self) -> list[tuple[int, str]]:
        """(recording id, file) of deleted recordings' files still there or not yet tried, oldest try first."""
        cur = await self._db().execute("SELECT recording_id, path FROM files_to_remove ORDER BY noted_at, path")
        return [(row["recording_id"], row["path"]) for row in await cur.fetchall()]

    async def names_file(self, path: str) -> bool:
        """True when a recording names a file of this name. Names are random, so this errs towards keeping."""
        tail = "/" + os.path.basename(path)
        cur = await self._db().execute("SELECT 1 FROM recordings WHERE substr(filepath, ?) = ?", (-len(tail), tail))
        return await cur.fetchone() is not None

    # ── KB Pushes ─────────────────────────────────────────────────────────────

    async def claim_kb_add(self, recording_id: int, owner: str, now: float, *, stale_before: float) -> bool:
        """True when *owner* alone may add the recording: it is free, already *owner*'s, or older than
        *stale_before*."""
        async with self._write() as conn:
            cur = await conn.execute(
                "UPDATE recordings SET kb_claimed_at=?, kb_claimed_by=? "
                "WHERE id=? AND (kb_claimed_at IS NULL OR kb_claimed_at<? OR kb_claimed_by=?)",
                (now, owner, recording_id, stale_before, owner),
            )
        return cur.rowcount == 1

    async def refresh_kb_add(self, recording_id: int, owner: str, now: float) -> None:
        """Say that *owner* is still adding the recording."""
        async with self._write() as conn:
            await conn.execute(
                "UPDATE recordings SET kb_claimed_at=? WHERE id=? AND kb_claimed_by=?", (now, recording_id, owner)
            )

    async def release_kb_add(self, recording_id: int, owner: str) -> None:
        """Give *owner*'s claim back; another's is left alone."""
        async with self._write() as conn:
            await conn.execute(
                "UPDATE recordings SET kb_claimed_at=NULL, kb_claimed_by=NULL WHERE id=? AND kb_claimed_by=?",
                (recording_id, owner),
            )

    async def fail_held_kb_add(self, recording_id: int, owner: str, stage: str, reason: str) -> None:
        """Keep a failure for *owner*, who found the add held by another; nothing once that one has stored it."""
        async with self._write() as conn:
            await conn.execute(
                "UPDATE recordings SET failure_stage=?, failure_reason=? "
                "WHERE id=? AND kb_claimed_by IS NOT NULL AND kb_claimed_by<>? "
                "AND NOT EXISTS (SELECT 1 FROM kb_pushes p WHERE p.recording_id=recordings.id)",
                (stage, reason, recording_id, owner),
            )

    async def create_kb_push(self, recording_id: int, kb_collection_id: str, pushed_by: str) -> int:
        cur = await self._db().execute(
            "INSERT INTO kb_pushes (recording_id, kb_collection_id, pushed_by) VALUES (?,?,?)",
            (recording_id, kb_collection_id, pushed_by),
        )
        await self._db().commit()
        return cur.lastrowid

    async def get_latest_kb_push(self, recording_id: int) -> dict | None:
        cur = await self._db().execute(
            "SELECT * FROM kb_pushes WHERE recording_id=? ORDER BY pushed_at DESC LIMIT 1",
            (recording_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


# ── Singleton ─────────────────────────────────────────────────────────────

_db_instance: Database | None = None
_db_lock = asyncio.Lock()  # serialises first-call construction (#22328)


async def get_transcriber_db() -> Database:
    """Get or create the singleton transcriber database instance.

    Migrations are applied inside ``connect()``. Callers do not need to call
    ``migrate()`` separately.

    Returns:
        Database: The shared database connection instance
    """
    global _db_instance
    if _db_instance is None:
        async with _db_lock:
            if _db_instance is None:  # re-check: another caller may have built it
                # The hold comes first: resolving the path reads the store a backend may be swapping (#23526).
                await asyncio.to_thread(hold_store_shared, transcriber_data_dir())
                db_path = str(transcriber_db_path())  # the backend's file too; its directory is made there (#23454)
                db = Database(db_path)
                await db.connect()  # publish the singleton only once setup succeeded
                _db_instance = db
                logger.info("Transcriber database initialized at %s", db_path)
    return _db_instance


async def close_transcriber_db() -> None:
    """Close and forget the singleton connection (worker shutdown, #20887).

    The connection is opened on the worker loop, so it must be closed there.
    """
    global _db_instance
    db, _db_instance = _db_instance, None
    if db is not None:
        await db.close()
