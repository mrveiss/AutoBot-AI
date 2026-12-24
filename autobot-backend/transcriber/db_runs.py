# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Runs and transcript versions (#23666).

A run writes a new version beside the old one and moves the recording's pointer to it only when it has
finished, so a failed run changes nothing a user can see and no earlier transcript or note is deleted.
Every state change is one conditional UPDATE, so two requests or two workers cannot both win.
"""

import json

import aiosqlite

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
)
_PUBLISH_SQL = """UPDATE recordings SET status='complete', transcript_version=?, language_detected=?,
    speaker_count=?, process_seconds=?, engine_used=?, separation_status=?, separation_reason=?,
    failed_turns=COALESCE(?, 0), noise_turns=COALESCE(?, 0), speech_model=?, speech_model_revision=?,
    speech_model_note=?, failure_stage=NULL, failure_reason=NULL WHERE id=? AND run_id=?"""
_RESTORE_SQL = """UPDATE recordings SET transcript_version=?, status='complete', run_id=run_id+1,
    failure_stage=NULL, failure_reason=NULL,
    speaker_count=(SELECT COUNT(*) FROM speakers WHERE recording_id=? AND version=?),
    (engine_used, language_detected, separation_status, separation_reason, failed_turns, noise_turns,
     speech_model, speech_model_revision, speech_model_note) =
    (SELECT engine_used, language_detected, separation_status, separation_reason, failed_turns, noise_turns,
     speech_model, speech_model_revision, speech_model_note FROM transcript_versions
     WHERE recording_id=? AND version=?)
    WHERE id=? AND (status IN ('complete','error')
        OR (status='processing' AND (heartbeat_at IS NULL OR heartbeat_at<?))) AND EXISTS
    (SELECT 1 FROM transcript_versions WHERE recording_id=? AND version=?)"""


_RESERVE_VERSION_SQL = (
    "UPDATE recordings SET reserved_version = 1 + MAX(reserved_version, transcript_version, "
    "COALESCE((SELECT MAX(version) FROM (SELECT version FROM segments WHERE recording_id=? "
    "UNION ALL SELECT version FROM speakers WHERE recording_id=?)), 0)) WHERE id=?"
)


def run_abandoned(recording: dict, now: float, stale_after: float) -> bool:
    """True for a run under way whose worker has stopped saying it is alive."""
    return recording["status"] == "processing" and (recording["heartbeat_at"] or 0) < now - stale_after


class RunStore:
    """Mixin of :class:`transcriber.database.Database`, which owns the connection."""

    def _db(self) -> aiosqlite.Connection:
        raise NotImplementedError

    async def _change(self, sql: str, params: tuple) -> bool:
        cur = await self._db().execute(sql, params)
        await self._db().commit()
        return cur.rowcount == 1

    async def queue_run(
        self,
        recording_id: int,
        *,
        now: float,
        stale_after: float,
        stuck_after: float,
        expected_speakers: int | None,
        language: str | None,
    ) -> bool:
        """Claim a finished, failed or abandoned recording for a new run; False if one is under way."""
        return await self._change(
            """UPDATE recordings SET status='pending', run_id=run_id+1, run_requested_at=?, heartbeat_at=NULL,
                   failure_stage=NULL, failure_reason=NULL, expected_speakers=?, requested_language=?
               WHERE id=? AND (status IN ('complete','error')
                   OR (status='pending' AND (run_requested_at IS NULL OR run_requested_at<?))
                   OR (status='processing' AND (heartbeat_at IS NULL OR heartbeat_at<?)))""",
            (now, expected_speakers, language, recording_id, now - stuck_after, now - stale_after),
        )

    async def cancel_queued_run(self, recording_id: int) -> bool:
        """Take back a run no worker has started; False if none is queued. An earlier transcript is kept (#23666)."""
        queued = "WHERE id=? AND status='pending' AND run_requested_at IS NOT NULL"
        shown = "EXISTS (SELECT 1 FROM segments WHERE recording_id=recordings.id AND version=transcript_version)"
        taken_back = "UPDATE recordings SET run_id=run_id+1, run_requested_at=NULL, "
        if await self._change(f"{taken_back} status='complete' {queued} AND {shown}", (recording_id,)):  # nosec B608
            return True
        return await self._change(
            f"{taken_back} status='error', failure_stage='Cancelled', "  # nosec B608  # constants only
            f"failure_reason='The queued run was cancelled.' {queued}",
            (recording_id,),
        )

    async def claim_run(self, recording_id: int, now: float) -> int | None:
        """A worker takes a pending recording; returns its run id, or None if it was not pending."""
        claimed = await self._change(
            "UPDATE recordings SET status='processing', heartbeat_at=?, run_id=run_id+1 "
            "WHERE id=? AND status='pending'",
            (now, recording_id),
        )
        if not claimed:
            return None
        cur = await self._db().execute("SELECT run_id FROM recordings WHERE id=?", (recording_id,))
        return (await cur.fetchone())[0]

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
        await self._db().execute(
            "INSERT OR IGNORE INTO transcript_versions (recording_id, version, engine_used, language_detected, "
            "separation_status, separation_reason, failed_turns, noise_turns, speech_model, "
            "speech_model_revision, speech_model_note) SELECT id, transcript_version, engine_used, "
            "language_detected, separation_status, separation_reason, failed_turns, noise_turns, speech_model, "
            "speech_model_revision, speech_model_note FROM recordings WHERE id=? AND EXISTS "
            "(SELECT 1 FROM segments s WHERE s.recording_id=recordings.id AND s.version=transcript_version)",
            (recording_id,),
        )
        await self._db().commit()

    async def publish_run(self, recording_id: int, run_id: int, version: int, done: dict) -> bool:
        """Show *version*, with its metadata, unless a later run has taken the recording."""
        values = tuple(done.get(name) for name in _DONE_FIELDS)
        published = await self._change(_PUBLISH_SQL, (version, *values, recording_id, run_id))
        if published:
            await self.keep_current_version(recording_id)
        return published

    async def fail_run(
        self, recording_id: int, run_id: int, stage: str, reason: str, process_seconds: float | None
    ) -> None:
        await self._change(
            "UPDATE recordings SET status='error', failure_stage=?, failure_reason=?, process_seconds=? "
            "WHERE id=? AND run_id=?",
            (stage, reason, process_seconds, recording_id, run_id),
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
        counts = {}
        for name, sql in _CORRECTION_COUNTS:
            cur = await self._db().execute(sql, (recording_id, recording_id))
            counts[name] = (await cur.fetchone())[0]
        return counts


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
        cur = await self._db().execute(
            "SELECT * FROM transcript_analyses WHERE recording_id=? ORDER BY action", (recording_id,)
        )
        return [{**dict(r), "missing": json.loads(r["missing"] or "[]")} for r in await cur.fetchall()]
