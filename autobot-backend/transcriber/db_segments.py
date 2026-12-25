# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Segment and note rows of the transcriber store (split out of database.py, #23661)."""

import json

import aiosqlite

from transcriber.corrections import words_for_text
from transcriber.db_runs import CURRENT_VERSION
from transcriber.db_schema import StaleTranscript


def _values(fields: dict) -> tuple:
    words = json.dumps(fields["words"]) if fields.get("words") else None
    return fields["start_time"], fields["end_time"], fields["text"], fields["original_text"], words


def _segment(row: aiosqlite.Row) -> dict:
    """A segment row with its stored word times decoded; absent stays ``None``."""
    segment = dict(row)
    segment["words"] = json.loads(segment["words"]) if segment.get("words") else None
    return segment


#: What a split or a join writes over: a row that differs in any of these is not the one it was made from.
_UNCHANGED = ("speaker_id", "start_time", "end_time", "text", "original_text", "words", "is_overlap", "version")


async def _require_unchanged(conn: aiosqlite.Connection, expected: dict) -> None:
    cur = await conn.execute("SELECT * FROM segments WHERE id=?", (expected["id"],))
    row = await cur.fetchone()
    stored = _segment(row) if row else None
    if stored is None or any(stored[k] != expected[k] for k in _UNCHANGED):
        raise StaleTranscript("the segment changed since it was read")


async def _require_neighbours(conn: aiosqlite.Connection, keep: dict, merged: dict) -> None:
    """Refuse when a segment now lies between the two, in the order the transcript is shown in."""
    first, second = sorted((row["start_time"], row["id"]) for row in (keep, merged))
    cur = await conn.execute(
        "SELECT 1 FROM segments WHERE recording_id=? AND version=? "
        "AND (start_time, id) > (?, ?) AND (start_time, id) < (?, ?) LIMIT 1",
        (keep["recording_id"], keep["version"], *first, *second),
    )
    if await cur.fetchone() is not None:
        raise StaleTranscript("another segment now lies between these two")


async def shown_segments(conn: aiosqlite.Connection, recording_id: int, limit: int | None, offset: int) -> list[dict]:
    cur = await conn.execute(
        f"SELECT * FROM segments WHERE recording_id=? AND version={CURRENT_VERSION} "  # nosec B608  # constant
        "ORDER BY start_time, id LIMIT ? OFFSET ?",
        (recording_id, recording_id, -1 if limit is None else limit, offset),
    )
    return [_segment(r) for r in await cur.fetchall()]


async def shown_notes(conn: aiosqlite.Connection, recording_id: int, limit: int | None, offset: int) -> list[dict]:
    cur = await conn.execute(
        f"SELECT n.* FROM notes n JOIN segments s ON s.id=n.segment_id WHERE n.recording_id=? "  # nosec B608
        f"AND s.version={CURRENT_VERSION} ORDER BY n.created_at LIMIT ? OFFSET ?",
        (recording_id, recording_id, -1 if limit is None else limit, offset),
    )
    return [dict(r) for r in await cur.fetchall()]


class SegmentStore:
    """Mixin of :class:`transcriber.database.Database`, which owns the connection."""

    def _db(self) -> aiosqlite.Connection:
        raise NotImplementedError

    # ── Segments ──────────────────────────────────────────────────────────────

    async def create_segment(
        self,
        recording_id: int,
        speaker_id: int | None,
        start_time: float,
        end_time: float,
        text: str,
        is_overlap: bool = False,
        words: list[dict] | None = None,
        version: int | None = None,
    ) -> int:
        cur = await self._db().execute(
            """INSERT INTO segments
               (recording_id, speaker_id, start_time, end_time, text, original_text, is_overlap, words, version)
               VALUES (?,?,?,?,?,?,?,?,COALESCE(?,(SELECT transcript_version FROM recordings WHERE id=?)))""",
            (
                recording_id,
                speaker_id,
                start_time,
                end_time,
                text,
                text,
                int(is_overlap),
                json.dumps(words) if words else None,
                version,
                recording_id,
            ),
        )
        await self._db().commit()
        return cur.lastrowid

    async def list_segments(self, recording_id: int, *, limit: int | None = None, offset: int = 0) -> list[dict]:
        return await shown_segments(self._db(), recording_id, limit, offset)

    async def get_segment(self, segment_id: int) -> dict | None:
        cur = await self._db().execute("SELECT * FROM segments WHERE id=?", (segment_id,))
        row = await cur.fetchone()
        return _segment(row) if row else None

    async def update_segment_text(self, segment_id: int, text: str, *, expected_text: str) -> None:
        """Raises :class:`StaleTranscript` when the stored text is no longer *expected_text*."""
        async with self._correction("segment", segment_id) as (conn, row):
            if row["text"] != expected_text:
                raise StaleTranscript("the segment changed since it was read")
            words = words_for_text(_segment(row)["words"], text)
            await conn.execute(
                "UPDATE segments SET text=?, words=?, is_edited=1 WHERE id=?",
                (text, json.dumps(words) if words else None, segment_id),
            )

    async def set_segment_speaker(self, segment_id: int, speaker_id: int) -> None:
        """Raises :class:`StaleTranscript` when the speaker is gone, e.g. merged into another meanwhile."""
        async with self._correction("segment", segment_id) as (conn, segment):
            cur = await conn.execute(
                "UPDATE segments SET speaker_id=?, is_edited=1 WHERE id=? AND EXISTS "
                "(SELECT 1 FROM speakers WHERE id=? AND recording_id=? AND version=?)",
                (speaker_id, segment_id, speaker_id, segment["recording_id"], segment["version"]),
            )
            if cur.rowcount != 1:
                raise StaleTranscript("that speaker is no longer in this transcript")

    async def apply_split(self, segment: dict, first: dict, second: dict) -> int:
        """Shorten *segment* to *first* (its notes stay) and add *second* after it.

        Raises :class:`StaleTranscript` when the row is no longer the one *first* and *second* were cut from.
        """
        segment_id = segment["id"]
        async with self._correction("segment", segment_id) as (conn, _):
            await _require_unchanged(conn, segment)
            cur = await conn.execute(
                "INSERT INTO segments (recording_id, speaker_id, start_time, end_time, text, original_text, "
                "is_edited, is_overlap, words, version) SELECT recording_id, speaker_id, ?, ?, ?, ?, 1, "
                "is_overlap, ?, version FROM segments WHERE id=?",
                (*_values(second), segment_id),
            )
            await conn.execute(
                "UPDATE segments SET start_time=?, end_time=?, text=?, original_text=?, words=?, is_edited=1 "
                "WHERE id=?",
                (*_values(first), segment_id),
            )
        return cur.lastrowid

    async def apply_join(self, keep: dict, merged: dict, joined: dict) -> None:
        """Write *joined* over *keep*, move the other segment's notes to it, then drop the merged row.

        Raises :class:`StaleTranscript` when either row changed since *joined* was made from them, or when
        they are no longer neighbours.
        """
        async with self._correction("segment", keep["id"]) as (conn, _):
            await _require_unchanged(conn, keep)
            await _require_unchanged(conn, merged)
            await _require_neighbours(conn, keep, merged)
            await conn.execute(
                "UPDATE segments SET start_time=?, end_time=?, text=?, original_text=?, words=?, is_overlap=?, "
                "is_edited=1 WHERE id=?",
                (*_values(joined), int(joined["is_overlap"]), keep["id"]),
            )
            await conn.execute("UPDATE notes SET segment_id=? WHERE segment_id=?", (keep["id"], merged["id"]))
            await conn.execute("DELETE FROM segments WHERE id=?", (merged["id"],))

    # ── Notes ─────────────────────────────────────────────────────────────────

    async def create_note(self, segment_id: int, recording_id: int, content: str) -> int:
        async with self._correction("segment", segment_id) as (conn, _):
            cur = await conn.execute(
                "INSERT INTO notes (segment_id, recording_id, content) VALUES (?,?,?)",
                (segment_id, recording_id, content),
            )
        return cur.lastrowid

    async def get_note(self, note_id: int) -> dict | None:
        cur = await self._db().execute("SELECT * FROM notes WHERE id=?", (note_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_notes(self, recording_id: int, *, limit: int | None = None, offset: int = 0) -> list[dict]:
        return await shown_notes(self._db(), recording_id, limit, offset)

    async def update_note(self, note_id: int, content: str) -> None:
        async with self._correction("note", note_id) as (conn, _):
            await conn.execute("UPDATE notes SET content=? WHERE id=?", (content, note_id))

    async def delete_note(self, note_id: int) -> None:
        async with self._correction("note", note_id) as (conn, _):
            await conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
