# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transcriber SQLite schema: the append-only migration list (split out of database.py, #23661), and the
write transaction every multi-statement change runs in."""

import contextlib
import re
import sqlite3
from typing import AsyncIterator, Iterator

import aiosqlite

from autobot_shared.sqlite_connection import apply_sqlite_pragmas_async

_ADD_COLUMN = re.compile(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", re.IGNORECASE)


class StaleTranscript(Exception):
    """The transcript changed under the caller, is being replaced, or is no longer shown; *code* says which."""

    def __init__(self, message: str, code: str = "changed") -> None:
        super().__init__(message)
        self.code = code


@contextlib.asynccontextmanager
async def write_transaction(path: str, *, reading: bool = False) -> AsyncIterator[aiosqlite.Connection]:
    """A connection of its own holding SQLite's write lock, so what is read inside stays true until commit.

    Separate from the shared connection, whose other coroutines would otherwise join the transaction.
    *reading* takes no write lock: every query inside then sees the store as it was at the first one.
    """
    async with aiosqlite.connect(path) as conn:
        conn.row_factory = aiosqlite.Row
        await apply_sqlite_pragmas_async(conn)
        await conn.execute("BEGIN" if reading else "BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            await conn.rollback()
            raise
        await conn.commit()


def _statements(script: str) -> Iterator[str]:
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending.strip()
            pending = ""


async def _column_exists(conn: aiosqlite.Connection, statement: str) -> bool:
    added = _ADD_COLUMN.match(statement)
    if added is None:
        return False
    cur = await conn.execute("SELECT 1 FROM pragma_table_info(?) WHERE name=?", added.groups())
    return await cur.fetchone() is not None


async def apply_schema_step(path: str, version: int, script: str) -> bool:
    """Run one migration and record it in one transaction; False when another process already has.

    The backend's workers and Celery may all open an old database at once. The version is re-read under
    the write lock, and a column an interrupted run already added is left as it is.
    """
    async with write_transaction(path) as conn:
        cur = await conn.execute("SELECT COALESCE(MAX(version), 0) FROM _schema_migrations")
        if (await cur.fetchone())[0] >= version:
            return False
        for statement in _statements(script):
            if not await _column_exists(conn, statement):
                await conn.execute(statement)
        await conn.execute("INSERT INTO _schema_migrations (version) VALUES (?)", (version,))
    return True


# Each tuple is (version, sql). Append new entries; never reorder or delete.
# Migration 1 uses CREATE TABLE IF NOT EXISTS so it is safe to run against an
# existing pre-migration database — tables already present are left untouched
# and the version row is inserted, bringing the DB under version-tracked control.
MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    user_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recordings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    filepath TEXT NOT NULL,
    duration REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    speaker_count INTEGER DEFAULT 0,
    process_seconds REAL,
    engine_used TEXT,
    language_detected TEXT,
    uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    user_id TEXT NOT NULL,
    failure_stage TEXT,
    failure_reason TEXT
);
CREATE TABLE IF NOT EXISTS speakers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    display_name TEXT NOT NULL,
    language TEXT
);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    speaker_id INTEGER REFERENCES speakers(id),
    start_time REAL NOT NULL,
    end_time REAL NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    original_text TEXT NOT NULL DEFAULT '',
    is_edited INTEGER NOT NULL DEFAULT 0,
    is_overlap INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    segment_id INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS kb_pushes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    kb_collection_id TEXT NOT NULL,
    pushed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    pushed_by TEXT NOT NULL
);
""",
    ),
    (
        2,
        """
CREATE INDEX IF NOT EXISTS idx_recordings_project_id ON recordings(project_id);
CREATE INDEX IF NOT EXISTS idx_speakers_recording_id ON speakers(recording_id);
CREATE INDEX IF NOT EXISTS idx_segments_recording_id ON segments(recording_id);
CREATE INDEX IF NOT EXISTS idx_segments_speaker_id ON segments(speaker_id);
CREATE INDEX IF NOT EXISTS idx_notes_recording_id ON notes(recording_id);
CREATE INDEX IF NOT EXISTS idx_notes_segment_id ON notes(segment_id);
""",
    ),
]
# Appended by #23661 and later: one entry per change, in order.
MIGRATIONS.append(
    (
        3,
        """
ALTER TABLE recordings ADD COLUMN separation_status TEXT;
ALTER TABLE recordings ADD COLUMN separation_reason TEXT;
""",
    )
)
MIGRATIONS.append(
    (
        4,
        """
ALTER TABLE segments ADD COLUMN words TEXT;
ALTER TABLE recordings ADD COLUMN expected_speakers INTEGER;
ALTER TABLE recordings ADD COLUMN failed_turns INTEGER NOT NULL DEFAULT 0;
ALTER TABLE recordings ADD COLUMN noise_turns INTEGER NOT NULL DEFAULT 0;
""",
    )
)
MIGRATIONS.append(
    (
        5,
        """
ALTER TABLE recordings ADD COLUMN speech_model TEXT;
ALTER TABLE recordings ADD COLUMN speech_model_revision TEXT;
ALTER TABLE recordings ADD COLUMN speech_model_note TEXT;
""",
    )
)
MIGRATIONS.append(
    (
        6,
        """
ALTER TABLE recordings ADD COLUMN transcript_version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE recordings ADD COLUMN run_id INTEGER NOT NULL DEFAULT 0;
ALTER TABLE recordings ADD COLUMN run_requested_at REAL;
ALTER TABLE recordings ADD COLUMN heartbeat_at REAL;
ALTER TABLE recordings ADD COLUMN requested_language TEXT;
ALTER TABLE speakers ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE segments ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
CREATE TABLE IF NOT EXISTS transcript_versions (
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    engine_used TEXT,
    PRIMARY KEY (recording_id, version)
);
""",
    )
)
MIGRATIONS.append(
    (
        7,
        """
CREATE TABLE IF NOT EXISTS project_speakers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    is_placeholder INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_project_speakers_project_id ON project_speakers(project_id);
ALTER TABLE speakers ADD COLUMN project_speaker_id INTEGER REFERENCES project_speakers(id) ON DELETE SET NULL;
""",
    )
)
MIGRATIONS.append((8, "ALTER TABLE recordings ADD COLUMN has_video INTEGER;"))  # NULL: not probed yet
MIGRATIONS.append(
    (
        9,
        """
CREATE TABLE IF NOT EXISTS transcript_analyses (
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    language TEXT,
    content TEXT NOT NULL,
    missing TEXT,
    fingerprint TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (recording_id, action)
);
""",
    )
)
# Metadata kept with each transcript version (#23666).
MIGRATIONS.append(
    (
        10,
        """
ALTER TABLE transcript_versions ADD COLUMN language_detected TEXT;
ALTER TABLE transcript_versions ADD COLUMN separation_status TEXT;
ALTER TABLE transcript_versions ADD COLUMN separation_reason TEXT;
ALTER TABLE transcript_versions ADD COLUMN failed_turns INTEGER NOT NULL DEFAULT 0;
ALTER TABLE transcript_versions ADD COLUMN noise_turns INTEGER NOT NULL DEFAULT 0;
ALTER TABLE transcript_versions ADD COLUMN speech_model TEXT;
ALTER TABLE transcript_versions ADD COLUMN speech_model_revision TEXT;
ALTER TABLE transcript_versions ADD COLUMN speech_model_note TEXT;
""",
    )
)
# The highest version number handed to a run, so two runs never get the same one (#23666).
MIGRATIONS.append((11, "ALTER TABLE recordings ADD COLUMN reserved_version INTEGER NOT NULL DEFAULT 0;"))
# A transcript from before #23666 is listed as a version too, also one without speech, with what is known about its run.
MIGRATIONS.append(
    (
        12,
        """
INSERT OR IGNORE INTO transcript_versions (recording_id, version, created_at, engine_used, language_detected,
    separation_status, separation_reason, failed_turns, noise_turns, speech_model, speech_model_revision,
    speech_model_note)
SELECT id, transcript_version, uploaded_at, engine_used, language_detected, separation_status, separation_reason,
    failed_turns, noise_turns, speech_model, speech_model_revision, speech_model_note
FROM recordings WHERE status='complete' OR EXISTS
    (SELECT 1 FROM segments s WHERE s.recording_id=recordings.id AND s.version=recordings.transcript_version);
""",
    )
)
# A recording another route handed over to the background run (transcriber/handover.py, #23731).
MIGRATIONS.append((13, "ALTER TABLE recordings ADD COLUMN handover TEXT;"))
# Who is adding the recording to the knowledge base now, so that two processes never add it at once (#23731).
MIGRATIONS.append(
    (
        14,
        """
ALTER TABLE recordings ADD COLUMN kb_claimed_at REAL;
ALTER TABLE recordings ADD COLUMN kb_claimed_by TEXT;
""",
    )
)
# Audio of deleted recordings that is not yet removed: written with the delete, cleared once the file is gone (#23906).
MIGRATIONS.append(
    (
        15,
        "CREATE TABLE IF NOT EXISTS files_to_remove (path TEXT PRIMARY KEY, recording_id INTEGER NOT NULL, "
        "noted_at REAL NOT NULL, arriving INTEGER NOT NULL DEFAULT 0);",
    )
)
# Which turns of a run were not recognised, and why (#24187).
MIGRATIONS.append(
    (
        16,
        """
ALTER TABLE recordings ADD COLUMN unrecognised_turns TEXT;
ALTER TABLE transcript_versions ADD COLUMN unrecognised_turns TEXT;
""",
    )
)
# How each version's speakers were separated, windows and settings, so that runs can be compared (#23944).
MIGRATIONS.append(
    (
        17,
        "CREATE TABLE IF NOT EXISTS separation_runs (recording_id INTEGER NOT NULL REFERENCES recordings(id) "
        "ON DELETE CASCADE, version INTEGER NOT NULL, method TEXT NOT NULL, PRIMARY KEY (recording_id, version));",
    )
)
