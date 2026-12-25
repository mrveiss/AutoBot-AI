# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A recording's speakers, the named speakers of a project, and the links between them (#23669).

Only names are kept: no voice profile and no embedding. A linked speaker's ``display_name`` is a copy of
the project name, so transcripts and exports show it, and keep it after the project speaker is removed.
"""

import aiosqlite

from autobot_shared.logging_manager import get_logger
from transcriber.db_runs import CURRENT_VERSION
from transcriber.db_schema import StaleTranscript

logger = get_logger(__name__)


class PeopleStore:
    """Mixin of :class:`transcriber.database.Database`, which owns the connection."""

    def _db(self) -> aiosqlite.Connection:
        raise NotImplementedError

    async def list_project_speakers(self, project_id: int) -> list[dict]:
        cur = await self._db().execute("SELECT * FROM project_speakers WHERE project_id=? ORDER BY id", (project_id,))
        return [dict(r) for r in await cur.fetchall()]

    async def get_project_speaker(self, person_id: int) -> dict | None:
        cur = await self._db().execute("SELECT * FROM project_speakers WHERE id=?", (person_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def add_project_speakers(self, project_id: int, names: list[str]) -> None:
        """Add each new name; blank and already listed names are skipped."""
        async with self._write() as conn:
            cur = await conn.execute("SELECT name FROM project_speakers WHERE project_id=?", (project_id,))
            known = {row["name"].casefold() for row in await cur.fetchall()}
            for name in (n.strip() for n in names):
                if name and name.casefold() not in known:
                    known.add(name.casefold())
                    await conn.execute(
                        "INSERT INTO project_speakers (project_id, name) VALUES (?,?)", (project_id, name)
                    )

    async def rename_project_speaker(self, person_id: int, name: str) -> None:
        async with self._write() as conn:
            await _rename_person(conn, person_id, name)

    async def remove_project_speaker(self, person_id: int) -> None:
        async with self._write() as conn:
            await conn.execute("UPDATE speakers SET project_speaker_id=NULL WHERE project_speaker_id=?", (person_id,))
            await conn.execute("DELETE FROM project_speakers WHERE id=?", (person_id,))

    async def link_speaker(self, speaker_id: int, person_id: int, *, only_unnamed: bool = False) -> None:
        """*only_unnamed* refuses, with :class:`StaleTranscript`, a speaker who has a name by now.

        Raises ``KeyError`` when the project speaker is gone.
        """
        async with self._correction("speaker", speaker_id) as (conn, speaker):
            if only_unnamed and speaker["display_name"] != speaker["label"]:
                raise StaleTranscript("This speaker has already been named", "already_named")
            cur = await conn.execute(
                "UPDATE speakers SET project_speaker_id=p.id, "
                "display_name=CASE WHEN p.is_placeholder THEN speakers.display_name ELSE p.name END "
                "FROM project_speakers p WHERE p.id=? AND speakers.id=?",
                (person_id, speaker_id),
            )
            if cur.rowcount != 1:
                raise KeyError(f"no project speaker with id={person_id}")

    async def unlink_speaker(self, speaker_id: int) -> None:
        async with self._correction("speaker", speaker_id) as (conn, _):
            await conn.execute(
                "UPDATE speakers SET project_speaker_id=NULL, display_name=label "
                "WHERE id=? AND project_speaker_id IS NOT NULL",
                (speaker_id,),
            )

    async def name_speaker(self, speaker_id: int, name: str) -> None:
        """A name typed on one recording: it names a linked placeholder, else it replaces the link."""
        async with self._correction("speaker", speaker_id) as (conn, speaker):
            cur = await conn.execute(
                "SELECT is_placeholder FROM project_speakers WHERE id=?", (speaker["project_speaker_id"],)
            )
            linked = await cur.fetchone()
            if linked and linked["is_placeholder"]:
                await _rename_person(conn, speaker["project_speaker_id"], name)
                return
            await conn.execute(
                "UPDATE speakers SET project_speaker_id=NULL, display_name=? WHERE id=?", (name, speaker_id)
            )


async def _rename_person(conn: aiosqlite.Connection, person_id: int, name: str) -> None:
    """Raises :class:`StaleTranscript` when somebody else in the project has the name: two could not be told apart."""
    cur = await conn.execute(
        "SELECT name FROM project_speakers WHERE id<>? "
        "AND project_id=(SELECT project_id FROM project_speakers WHERE id=?)",
        (person_id, person_id),
    )
    if name.casefold() in {row["name"].casefold() for row in await cur.fetchall()}:
        raise StaleTranscript("Another speaker of the project has this name", "name_taken")
    await conn.execute("UPDATE project_speakers SET name=?, is_placeholder=0 WHERE id=?", (name, person_id))
    await conn.execute("UPDATE speakers SET display_name=? WHERE project_speaker_id=?", (name, person_id))


async def shown_speakers(conn: aiosqlite.Connection, recording_id: int, limit: int | None, offset: int) -> list[dict]:
    cur = await conn.execute(
        f"SELECT * FROM speakers WHERE recording_id=? AND version={CURRENT_VERSION} "  # nosec B608  # constant
        "ORDER BY id LIMIT ? OFFSET ?",
        (recording_id, recording_id, -1 if limit is None else limit, offset),
    )
    return [dict(r) for r in await cur.fetchall()]


async def seed_placeholders(conn: aiosqlite.Connection, recording_id: int) -> None:
    """On a project's first transcript, one placeholder per separated speaker, linked (#23669).

    For the transaction that shows the transcript: of two shown at once, one is then the first. Later recordings
    are left unlinked: who is who there is not something to guess. A failure here undoes only the placeholders,
    so it does not take the transcript with it.
    """
    await conn.execute("SAVEPOINT placeholders")
    try:
        await _add_placeholders(conn, recording_id)
    except aiosqlite.Error:
        logger.exception("Recording %d is transcribed, but its project speakers were not listed", recording_id)
        await conn.execute("ROLLBACK TO placeholders")
    await conn.execute("RELEASE placeholders")


async def _add_placeholders(conn: aiosqlite.Connection, recording_id: int) -> None:
    cur = await conn.execute(
        "SELECT r.project_id, (SELECT COUNT(*) FROM project_speakers p WHERE p.project_id=r.project_id) "
        "+ (SELECT COUNT(*) FROM segments s JOIN recordings o ON o.id=s.recording_id "
        "AND s.version=o.transcript_version "  # a draft no one has seen is not a transcript
        "WHERE o.project_id=r.project_id AND o.id<>r.id) FROM recordings r WHERE r.id=?",
        (recording_id,),
    )
    row = await cur.fetchone()
    if row is None or row[1]:
        return
    for speaker in await shown_speakers(conn, recording_id, None, 0):
        added = await conn.execute(
            "INSERT INTO project_speakers (project_id, name, is_placeholder) VALUES (?,?,1)",
            (row[0], speaker["display_name"]),
        )
        await conn.execute("UPDATE speakers SET project_speaker_id=? WHERE id=?", (added.lastrowid, speaker["id"]))


async def _merge_side(conn: aiosqlite.Connection, speaker_id: int) -> aiosqlite.Row:
    cur = await conn.execute(
        "SELECT recording_id, version FROM speakers WHERE id=?",
        (speaker_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise KeyError(f"no speaker with id={speaker_id}")
    return row


class SpeakerStore:
    """Mixin of :class:`transcriber.database.Database`, which owns the connection."""

    def _db(self) -> aiosqlite.Connection:
        raise NotImplementedError

    # ── Speakers ──────────────────────────────────────────────────────────────

    async def create_speaker(
        self, recording_id: int, label: str, display_name: str, language: str | None, version: int | None = None
    ) -> int:
        cur = await self._db().execute(
            f"INSERT INTO speakers (recording_id, label, display_name, language, version) "  # nosec B608  # constant
            f"VALUES (?,?,?,?,COALESCE(?,{CURRENT_VERSION}))",
            (recording_id, label, display_name, language, version, recording_id),
        )
        await self._db().commit()
        return cur.lastrowid

    async def list_speakers(self, recording_id: int, *, limit: int | None = None, offset: int = 0) -> list[dict]:
        return await shown_speakers(self._db(), recording_id, limit, offset)

    async def get_speaker(self, speaker_id: int) -> dict | None:
        cur = await self._db().execute("SELECT * FROM speakers WHERE id=?", (speaker_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def merge_speakers(self, source_speaker_id: int, target_speaker_id: int) -> None:
        """Move the source speaker's segments to the target and delete the source.

        Both must belong to the shown transcript of one recording. The moved segments are marked edited, so
        running the recording again asks for confirmation first (#23666).
        """
        async with self._correction("speaker", source_speaker_id) as (conn, source):
            target = await _merge_side(conn, target_speaker_id)
            if source["recording_id"] != target["recording_id"]:
                raise ValueError("Cannot merge speakers from different recordings")
            if source_speaker_id == target_speaker_id:
                raise ValueError("Cannot merge a speaker into itself")
            if source["version"] != target["version"]:
                raise StaleTranscript("a speaker belongs to a version that is not shown", "old_version")
            await conn.execute(
                "UPDATE segments SET speaker_id=?, is_edited=1 WHERE speaker_id=?",
                (target_speaker_id, source_speaker_id),
            )
            await conn.execute("DELETE FROM speakers WHERE id=?", (source_speaker_id,))
