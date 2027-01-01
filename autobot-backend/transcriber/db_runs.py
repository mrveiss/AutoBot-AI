# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Runs and transcript versions (#23666).

A run writes a new version beside the old one and moves the recording's pointer to it only when it has
finished, so a failed run changes nothing a user can see and no earlier transcript or note is deleted.
Every state change is one conditional UPDATE, so two requests or two workers cannot both win.
"""

import contextlib
import json
import time
from typing import AsyncIterator, Awaitable, Callable

import aiosqlite

from autobot_shared.env_registry import env
from transcriber.db_schema import StaleTranscript

CURRENT_VERSION = "(SELECT transcript_version FROM recordings WHERE id=?)"

_EDITED_SQL = "SELECT COUNT(*) FROM segments WHERE recording_id=? AND is_edited=1 AND version="  # nosec B608
_NOTES_SQL = "SELECT COUNT(*) FROM notes n JOIN segments s ON s.id=n.segment_id WHERE n.recording_id=? "  # nosec B608
_RENAMED_SQL = "SELECT COUNT(*) FROM speakers WHERE recording_id=? AND display_name<>label AND version="  # nosec B608
_CORRECTION_COUNTS = (
    ("edited_segments", _EDITED_SQL + CURRENT_VERSION),
    ("notes", _NOTES_SQL + "AND s.version=" + CURRENT_VERSION),
    ("renamed_speakers", _RENAMED_SQL + CURRENT_VERSION),
)


_DONE_FIELDS = (
    "language",
    "speaker_count",
    "process_seconds",
    "engine",
    "separation_status",
    "separation_reason",
    "failed_turns",
    "noise_turns",
    "speech_model",
    "speech_model_revision",
    "speech_model_note",
    "unrecognised_turns",
)
_PUBLISH_SQL = """UPDATE recordings SET status='complete', transcript_version=?, language_detected=?,
    speaker_count=?, process_seconds=?, engine_used=?, separation_status=?, separation_reason=?,
    failed_turns=COALESCE(?, 0), noise_turns=COALESCE(?, 0), speech_model=?, speech_model_revision=?,
    speech_model_note=?, unrecognised_turns=?, failure_stage=NULL, failure_reason=NULL WHERE id=? AND run_id=?"""
_KEEP_VERSION_SQL = """INSERT OR IGNORE INTO transcript_versions (recording_id, version, engine_used,
    language_detected, separation_status, separation_reason, failed_turns, noise_turns, speech_model,
    speech_model_revision, speech_model_note, unrecognised_turns) SELECT id, transcript_version, engine_used,
    language_detected, separation_status, separation_reason, failed_turns, noise_turns, speech_model,
    speech_model_revision, speech_model_note, unrecognised_turns FROM recordings WHERE id=?"""
#: An upload that no run has finished has nothing to list; a finished run is listed even when nothing was said,
#: also one from before versions were kept.
_KEEP_SHOWN_SQL = (
    _KEEP_VERSION_SQL + " AND (status='complete' OR EXISTS "  # nosec B608  # constants only
    "(SELECT 1 FROM segments s WHERE s.recording_id=recordings.id "
    "AND s.version=recordings.transcript_version))"
)
_HAS_RESULT = (
    "(EXISTS (SELECT 1 FROM transcript_versions v WHERE v.recording_id=recordings.id "
    "AND v.version=recordings.transcript_version) OR EXISTS (SELECT 1 FROM segments s "
    "WHERE s.recording_id=recordings.id AND s.version=recordings.transcript_version))"
)
_CANCEL_SQL = (
    "UPDATE recordings SET run_id=run_id+1, run_requested_at=NULL, "  # nosec B608  # constants only
    f"status=CASE WHEN {_HAS_RESULT} THEN 'complete' ELSE 'error' END, "
    f"failure_stage=CASE WHEN {_HAS_RESULT} THEN NULL ELSE 'Cancelled' END, "
    f"failure_reason=CASE WHEN {_HAS_RESULT} THEN NULL ELSE 'The queued run was cancelled.' END "
    "WHERE id=? AND status='pending' AND run_requested_at IS NOT NULL"
)
_RESTORE_SQL = """UPDATE recordings SET transcript_version=?, status='complete', run_id=run_id+1,
    failure_stage=NULL, failure_reason=NULL,
    speaker_count=(SELECT COUNT(*) FROM speakers WHERE recording_id=? AND version=?),
    (engine_used, language_detected, separation_status, separation_reason, failed_turns, noise_turns,
     speech_model, speech_model_revision, speech_model_note, unrecognised_turns) =
    (SELECT engine_used, language_detected, separation_status, separation_reason, failed_turns, noise_turns,
     speech_model, speech_model_revision, speech_model_note, unrecognised_turns FROM transcript_versions
     WHERE recording_id=? AND version=?)
    WHERE id=? AND (status IN ('complete','error')
        OR (status='processing' AND (heartbeat_at IS NULL OR heartbeat_at<?))) AND EXISTS
    (SELECT 1 FROM transcript_versions WHERE recording_id=? AND version=?)"""


_RESERVE_VERSION_SQL = (
    "UPDATE recordings SET reserved_version = 1 + MAX(reserved_version, transcript_version, "
    "COALESCE((SELECT MAX(version) FROM (SELECT version FROM segments WHERE recording_id=? "
    "UNION ALL SELECT version FROM speakers WHERE recording_id=?)), 0)) WHERE id=?"
)


_CORRECTED_ROW = {
    "segment": "SELECT * FROM segments WHERE id=?",
    "speaker": "SELECT * FROM speakers WHERE id=?",
    "note": "SELECT n.*, s.version FROM notes n JOIN segments s ON s.id=n.segment_id WHERE n.id=?",
}
_RETIRE_SQL = (
    "UPDATE recordings SET run_id=run_id+1, status='error', failure_stage='Abandoned', "
    "failure_reason='The run stopped without a result.' WHERE id=?"
)


def run_is_live(recording: dict | aiosqlite.Row, now: float) -> bool:
    """True while a run is queued, however long the queue, or under way with a fresh heartbeat.

    A queued run will replace what is shown, so an edit made meanwhile would drop out of sight. One the queue
    lost can be cancelled or asked for again; a run whose worker died blocks nothing.
    """
    if recording["status"] == "processing":
        return (recording["heartbeat_at"] or 0) >= now - env("AUTOBOT_TRANSCRIBER_STALE_AFTER_SECONDS")
    return recording["status"] == "pending" and bool(recording["run_requested_at"])


async def _admit_correction(conn: aiosqlite.Connection, recording_id: int, version: int) -> None:
    """Refuse a correction that a run would hide, in the transaction that writes it.

    A run whose worker stopped is retired here: should that worker come back, it can no longer publish over
    the correction.
    """
    cur = await conn.execute(
        "SELECT status, run_requested_at, heartbeat_at, transcript_version FROM recordings WHERE id=?", (recording_id,)
    )
    recording = await cur.fetchone()
    if run_is_live(recording, time.time()):
        raise StaleTranscript("This recording is being processed.", "already_running")
    if version != recording["transcript_version"]:
        raise StaleTranscript("This belongs to an earlier transcript.", "old_version")
    if recording["status"] == "processing":
        await conn.execute(_RETIRE_SQL, (recording_id,))


class UnconfirmedCorrections(Exception):
    """A new run would hide corrections the user has not been asked about; *counts* says how many."""

    def __init__(self, counts: dict[str, int]) -> None:
        super().__init__("the transcript holds corrections")
        self.counts = counts


async def _corrections(conn: aiosqlite.Connection, recording_id: int) -> dict[str, int]:
    counts = {}
    for name, sql in _CORRECTION_COUNTS:
        cur = await conn.execute(sql, (recording_id, recording_id))
        counts[name] = (await cur.fetchone())[0]
    return counts


class RunStore:
    """Mixin of :class:`transcriber.database.Database`, which owns the connection."""

    def _db(self) -> aiosqlite.Connection:
        raise NotImplementedError

    async def _change(self, sql: str, params: tuple) -> bool:
        cur = await self._db().execute(sql, params)
        await self._db().commit()
        return cur.rowcount == 1

    @contextlib.asynccontextmanager
    async def _correction(self, kind: str, row_id: int) -> AsyncIterator[tuple[aiosqlite.Connection, aiosqlite.Row]]:
        """The write transaction of one correction: the row as it is now, and nothing can start a run meanwhile."""
        async with self._write() as conn:
            cur = await conn.execute(_CORRECTED_ROW[kind], (row_id,))
            row = await cur.fetchone()
            if row is None:
                raise KeyError(f"no {kind} with id={row_id}")
            await _admit_correction(conn, row["recording_id"], row["version"])
            yield conn, row

    async def queue_run(
        self,
        recording_id: int,
        *,
        now: float,
        stale_after: float,
        stuck_after: float,
        expected_speakers: int | None,
        language: str | None,
        confirmed: bool = True,
    ) -> int | None:
        """Claim a finished, failed or abandoned recording for a new run; its run id, or None if one is under way.

        Raises :class:`UnconfirmedCorrections` when the shown transcript holds any and *confirmed* is false.
        """
        async with self._write() as conn:
            if not confirmed and any((counts := await _corrections(conn, recording_id)).values()):
                raise UnconfirmedCorrections(counts)
            cur = await conn.execute(
                """UPDATE recordings SET status='pending', run_id=run_id+1, run_requested_at=?, heartbeat_at=NULL,
                       failure_stage=NULL, failure_reason=NULL, expected_speakers=?, requested_language=?
                   WHERE id=? AND (status IN ('complete','error')
                       OR (status='pending' AND (run_requested_at IS NULL OR run_requested_at<?))
                       OR (status='processing' AND (heartbeat_at IS NULL OR heartbeat_at<?))) RETURNING run_id""",
                (now, expected_speakers, language, recording_id, now - stuck_after, now - stale_after),
            )
            rows = await cur.fetchall()
        return rows[0]["run_id"] if rows else None

    async def note_run_sent(self, recording_id: int, run_id: int, now: float) -> None:
        """Queued run *run_id* is with the broker; a later run of the recording is not touched."""
        await self._change(
            "UPDATE recordings SET run_requested_at=? WHERE id=? AND run_id=? AND status='pending'",
            (now, recording_id, run_id),
        )

    async def fail_unsent_run(self, recording_id: int, run_id: int, stage: str, reason: str) -> None:
        """Queued run *run_id* never reached the broker; a later run of the recording is not touched."""
        await self._change(
            "UPDATE recordings SET status='error', failure_stage=?, failure_reason=? "
            "WHERE id=? AND run_id=? AND status='pending'",
            (stage, reason, recording_id, run_id),
        )

    async def cancel_queued_run(self, recording_id: int) -> bool:
        """Take back a run no worker has started; False if none is queued. An earlier transcript is kept (#23666)."""
        return await self._change(_CANCEL_SQL, (recording_id,))

    async def claim_run(self, recording_id: int, now: float, *, queued_run: int | None = None) -> int | None:
        """A worker takes a pending recording; returns its run id, or None if it was not pending.

        *queued_run* is the run whose options the worker has read: None too when another has taken its place.
        """
        cur = await self._db().execute(
            "UPDATE recordings SET status='processing', heartbeat_at=?, run_id=run_id+1 "
            "WHERE id=? AND status='pending' AND run_id=COALESCE(?, run_id) RETURNING run_id",
            (now, recording_id, queued_run),
        )
        rows = await cur.fetchall()
        await self._db().commit()
        return rows[0]["run_id"] if rows else None

    async def heartbeat(self, recording_id: int, run_id: int, now: float) -> None:
        await self._change("UPDATE recordings SET heartbeat_at=? WHERE id=? AND run_id=?", (now, recording_id, run_id))

    async def next_version(self, recording_id: int) -> int:
        """Reserve a version number that is not the shown one, has no rows and no other run was given."""
        async with self._write() as conn:
            await conn.execute(_RESERVE_VERSION_SQL, (recording_id, recording_id, recording_id))
            cur = await conn.execute("SELECT reserved_version FROM recordings WHERE id=?", (recording_id,))
            return (await cur.fetchone())[0]

    async def keep_current_version(self, recording_id: int) -> None:
        """List the current transcript as a version, with the metadata of the run that made it."""
        await self._change(_KEEP_SHOWN_SQL, (recording_id,))

    async def publish_run(
        self,
        recording_id: int,
        run_id: int,
        version: int,
        done: dict,
        *,
        also: Callable[[aiosqlite.Connection, int], Awaitable[None]] | None = None,
    ) -> bool:
        """Show *version* and list it, with its metadata, unless a later run has taken the recording.

        One transaction: a transcript is never shown without being in the list of versions. *also* is given that
        transaction and the recording once the version is shown.
        """
        values = tuple(done.get(name) for name in _DONE_FIELDS)
        async with self._write() as conn:
            cur = await conn.execute(_PUBLISH_SQL, (version, *values, recording_id, run_id))
            if cur.rowcount != 1:
                return False
            await conn.execute(_KEEP_VERSION_SQL, (recording_id,))
            if also is not None:
                await also(conn, recording_id)
        return True

    async def fail_run(
        self, recording_id: int, run_id: int, stage: str, reason: str, process_seconds: float | None
    ) -> None:
        """Mark the run as failed; one that has published its transcript, or was replaced, is left as it is."""
        await self._change(
            "UPDATE recordings SET status='error', failure_stage=?, failure_reason=?, process_seconds=? "
            "WHERE id=? AND run_id=? AND status='processing'",
            (stage, reason, process_seconds, recording_id, run_id),
        )

    async def record_separation_method(self, recording_id: int, version: int, method: dict) -> None:
        """Keep how *version*'s speakers were separated; versions are never reused, so it stays with its turns."""
        await self._change(
            "INSERT OR REPLACE INTO separation_runs (recording_id, version, method) VALUES (?,?,?)",
            (recording_id, version, json.dumps(method)),
        )

    async def list_versions(self, recording_id: int) -> list[dict]:
        cur = await self._db().execute(
            "SELECT v.version, v.created_at, v.engine_used, v.version=r.transcript_version AS is_current "
            "FROM transcript_versions v JOIN recordings r ON r.id=v.recording_id "
            "WHERE v.recording_id=? ORDER BY v.version DESC",
            (recording_id,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def restore_version(self, recording_id: int, version: int, *, now: float, stale_after: float) -> bool:
        """Show an earlier version again; False if unknown or a run is under way.

        An abandoned run does not block it, and the new run id keeps its late worker from publishing.
        """
        pair = (recording_id, version)
        params = (version, *pair, *pair, recording_id, now - stale_after, *pair)
        return await self._change(_RESTORE_SQL, params)

    async def corrections(self, recording_id: int) -> dict[str, int]:
        """What the user has added to the current transcript by hand."""
        return await _corrections(self._db(), recording_id)


class AnalysisStore:
    """Mixin of :class:`transcriber.database.Database`."""

    def _db(self) -> aiosqlite.Connection:
        raise NotImplementedError

    async def save_analysis(
        self, recording_id: int, action: str, language: str | None, content: str, missing: list, fingerprint: str
    ) -> None:
        await self._db().execute(
            """INSERT OR REPLACE INTO transcript_analyses
               (recording_id, action, language, content, missing, fingerprint) VALUES (?,?,?,?,?,?)""",
            (recording_id, action, language, content, json.dumps(missing), fingerprint),
        )
        await self._db().commit()

    async def list_analyses(self, recording_id: int) -> list[dict]:
        return await saved_analyses(self._db(), recording_id)


async def saved_analyses(conn: aiosqlite.Connection, recording_id: int) -> list[dict]:
    cur = await conn.execute("SELECT * FROM transcript_analyses WHERE recording_id=? ORDER BY action", (recording_id,))
    return [{**dict(r), "missing": json.loads(r["missing"] or "[]")} for r in await cur.fetchall()]
