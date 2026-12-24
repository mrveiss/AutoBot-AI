# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A recording's speakers, the named speakers of a project, and the links between them (#23669).

Only names are kept: no voice profile and no embedding. A linked speaker's ``display_name`` is a copy of
the project name, so transcripts and exports show it, and keep it after the project speaker is removed.
"""

import aiosqlite

from transcriber.db_runs import CURRENT_VERSION
from transcriber.db_schema import StaleTranscript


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
        known = {p["name"].casefold() for p in await self.list_project_speakers(project_id)}
        for name in (n.strip() for n in names):
            if name and name.casefold() not in known:
                known.add(name.casefold())
                await self._db().execute(
                    "INSERT INTO project_speakers (project_id, name) VALUES (?,?)", (project_id, name)
                )
        await self._db().commit()

    async def rename_project_speaker(self, person_id: int, name: str) -> None:
        await self._db().execute("UPDATE project_speakers SET name=?, is_placeholder=0 WHERE id=?", (name, person_id))
        await self._db().execute("UPDATE speakers SET display_name=? WHERE project_speaker_id=?", (name, person_id))
        await self._db().commit()

    async def remove_project_speaker(self, person_id: int) -> None:
        await self._db().execute("UPDATE speakers SET project_speaker_id=NULL WHERE project_speaker_id=?", (person_id,))
        await self._db().execute("DELETE FROM project_speakers WHERE id=?", (person_id,))
        await self._db().commit()

    async def link_speaker(self, speaker_id: int, person_id: int) -> None:
        await self._db().execute(
            "UPDATE speakers SET project_speaker_id=p.id, "
            "display_name=CASE WHEN p.is_placeholder THEN speakers.display_name ELSE p.name END "
            "FROM project_speakers p WHERE p.id=? AND speakers.id=?",
            (person_id, speaker_id),
        )
        await self._db().commit()

    async def unlink_speaker(self, speaker_id: int) -> None:
        await self._db().execute(
            "UPDATE speakers SET project_speaker_id=NULL, display_name=label "
            "WHERE id=? AND project_speaker_id IS NOT NULL",
            (speaker_id,),
        )
        await self._db().commit()

    async def name_speaker(self, speaker_id: int, name: str) -> None:
        """A name typed on one recording: it names a linked placeholder, else it replaces the link."""
        cur = await self._db().execute(
            "SELECT p.id, p.is_placeholder FROM speakers s JOIN project_speakers p ON p.id=s.project_speaker_id "
            "WHERE s.id=?",
            (speaker_id,),
        )
        linked = await cur.fetchone()
        if linked and linked["is_placeholder"]:
            await self.rename_project_speaker(linked["id"], name)
            return
        await self._db().execute("UPDATE speakers SET project_speaker_id=NULL WHERE id=?", (speaker_id,))
        await self.update_speaker(speaker_id, name)

    async def seed_project_speakers(self, recording_id: int) -> None:
        """On a project's first transcript, one placeholder per separated speaker, linked (#23669).

        Later recordings are left unlinked: who is who there is not something to guess.
        """
        cur = await self._db().execute(
            "SELECT r.project_id, (SELECT COUNT(*) FROM project_speakers p WHERE p.project_id=r.project_id) "
            "+ (SELECT COUNT(*) FROM segments s JOIN recordings o ON o.id=s.recording_id "
            "WHERE o.project_id=r.project_id AND o.id<>r.id) FROM recordings r WHERE r.id=?",
            (recording_id,),
        )
        row = await cur.fetchone()
        if row is None or row[1]:
            return
        for speaker in await self.list_speakers(recording_id):
            added = await self._db().execute(
                "INSERT INTO project_speakers (project_id, name, is_placeholder) VALUES (?,?,1)",
                (row[0], speaker["display_name"]),
            )
            await self._db().execute(
                "UPDATE speakers SET project_speaker_id=? WHERE id=?", (added.lastrowid, speaker["id"])
            )
        await self._db().commit()


async def _merge_side(conn: aiosqlite.Connection, speaker_id: int) -> aiosqlite.Row:
    cur = await conn.execute(
        "SELECT s.recording_id, s.version, r.transcript_version AS shown FROM speakers s "
        "JOIN recordings r ON r.id=s.recording_id WHERE s.id=?",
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
        cur = await self._db().execute(
            f"SELECT * FROM speakers WHERE recording_id=? AND version={CURRENT_VERSION} "  # nosec B608  # constant
            "ORDER BY id LIMIT ? OFFSET ?",
            (recording_id, recording_id, -1 if limit is None else limit, offset),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_speaker(self, speaker_id: int) -> dict | None:
        cur = await self._db().execute("SELECT * FROM speakers WHERE id=?", (speaker_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def update_speaker(self, speaker_id: int, display_name: str) -> None:
        cur = await self._db().execute("UPDATE speakers SET display_name=? WHERE id=?", (display_name, speaker_id))
        await self._db().commit()
        if cur.rowcount == 0:
            raise KeyError(f"no speaker with id={speaker_id}")

    async def merge_speakers(self, source_speaker_id: int, target_speaker_id: int) -> None:
        """Move the source speaker's segments to the target and delete the source.

        Both must belong to the shown transcript of one recording. The moved segments are marked edited, so
        running the recording again asks for confirmation first (#23666).
        """
        async with self._write() as conn:
            source = await _merge_side(conn, source_speaker_id)
            target = await _merge_side(conn, target_speaker_id)
            if source["recording_id"] != target["recording_id"]:
                raise ValueError("Cannot merge speakers from different recordings")
            if source_speaker_id == target_speaker_id:
                raise ValueError("Cannot merge a speaker into itself")
            if source["version"] != source["shown"] or target["version"] != target["shown"]:
                raise StaleTranscript("a speaker belongs to a version that is not shown")
            await conn.execute(
                "UPDATE segments SET speaker_id=?, is_edited=1 WHERE speaker_id=?",
                (target_speaker_id, source_speaker_id),
            )
            await conn.execute("DELETE FROM speakers WHERE id=?", (source_speaker_id,))
