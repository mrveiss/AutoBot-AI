# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaker rows of the transcriber store (split out of database.py, #23661)."""

import aiosqlite

from transcriber.db_runs import CURRENT_VERSION


class SpeakerStore:
    """Mixin of :class:`transcriber.database.Database`, which owns the connection."""

    def _db(self) -> aiosqlite.Connection:
        raise NotImplementedError

    # ── Speakers ──────────────────────────────────────────────────────────────

    async def create_speaker(
        self, recording_id: int, label: str, display_name: str, language: str | None, version: int | None = None
    ) -> int:
        cur = await self._db().execute(
            f"INSERT INTO speakers (recording_id, label, display_name, language, version) "  # nosec B608 - constant
            f"VALUES (?,?,?,?,COALESCE(?,{CURRENT_VERSION}))",
            (recording_id, label, display_name, language, version, recording_id),
        )
        await self._db().commit()
        return cur.lastrowid

    async def list_speakers(self, recording_id: int, *, limit: int | None = None, offset: int = 0) -> list[dict]:
        cur = await self._db().execute(
            f"SELECT * FROM speakers WHERE recording_id=? AND version={CURRENT_VERSION} "  # nosec B608 - constant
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
        """Merge source speaker into target speaker.

        All segments referencing source will point to target, then source is deleted.
        """
        # Verify both speakers exist and belong to the same recording
        src_cur = await self._db().execute("SELECT recording_id FROM speakers WHERE id=?", (source_speaker_id,))
        src_row = await src_cur.fetchone()
        if not src_row:
            raise KeyError(f"no speaker with id={source_speaker_id}")

        tgt_cur = await self._db().execute("SELECT recording_id FROM speakers WHERE id=?", (target_speaker_id,))
        tgt_row = await tgt_cur.fetchone()
        if not tgt_row:
            raise KeyError(f"no speaker with id={target_speaker_id}")

        if src_row[0] != tgt_row[0]:
            raise ValueError("Cannot merge speakers from different recordings")

        if source_speaker_id == target_speaker_id:
            raise ValueError("Cannot merge a speaker into itself")

        # Update all segments that reference source speaker to point to target speaker
        await self._db().execute(
            "UPDATE segments SET speaker_id=? WHERE speaker_id=?", (target_speaker_id, source_speaker_id)
        )

        # Delete the source speaker
        await self._db().execute("DELETE FROM speakers WHERE id=?", (source_speaker_id,))
        await self._db().commit()
