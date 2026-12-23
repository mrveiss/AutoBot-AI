# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transcriber SQLite schema: the append-only migration list (split out of database.py, #23661)."""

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
MIGRATIONS.append((8, "ALTER TABLE recordings ADD COLUMN has_video INTEGER NOT NULL DEFAULT 0;"))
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
