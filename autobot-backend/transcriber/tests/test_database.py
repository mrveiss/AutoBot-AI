# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
import asyncio

import aiosqlite
import pytest
import pytest_asyncio

import transcriber.database as tdb
from transcriber.database import Database
from transcriber.db_schema import MIGRATIONS


@pytest_asyncio.fixture
async def db(tmp_path):
    d = Database(str(tmp_path / "test.db"))
    await d.connect()
    yield d
    await d.close()


@pytest.mark.asyncio
async def test_create_and_get_project(db):
    pid = await db.create_project("My Project", "A test project", user_id="u1")
    assert isinstance(pid, int)
    project = await db.get_project(pid)
    assert project["name"] == "My Project"
    assert project["description"] == "A test project"
    assert project["user_id"] == "u1"


@pytest.mark.asyncio
async def test_list_projects_user_scoped(db):
    await db.create_project("P1", "", user_id="u1")
    await db.create_project("P2", "", user_id="u2")
    results = await db.list_projects(user_id="u1")
    assert len(results) == 1
    assert results[0]["name"] == "P1"


@pytest.mark.asyncio
async def test_delete_project_cascades(db):
    pid = await db.create_project("P", "", user_id="u1")
    rid = await db.create_recording(pid, "file.wav", "/tmp/file.wav", user_id="u1")
    await db.delete_project(pid)
    assert await db.get_project(pid) is None
    assert await db.get_recording(rid) is None


# ── GH#9056: update/delete raise KeyError on nonexistent ID ───────────────────


@pytest.mark.asyncio
async def test_update_project_missing_raises(db):
    with pytest.raises(KeyError):
        await db.update_project(9999, "x", "y")


@pytest.mark.asyncio
async def test_delete_project_missing_raises(db):
    with pytest.raises(KeyError):
        await db.delete_project(9999)


@pytest.mark.asyncio
async def test_update_recording_status_missing_raises(db):
    with pytest.raises(KeyError):
        await db.update_recording_status(9999, "done")


@pytest.mark.asyncio
async def test_delete_recording_missing_raises(db):
    with pytest.raises(KeyError):
        await db.delete_recording(9999)


@pytest.mark.asyncio
async def test_update_speaker_missing_raises(db):
    with pytest.raises(KeyError):
        await db.name_speaker(9999, "Alice")


@pytest.mark.asyncio
async def test_update_segment_text_missing_raises(db):
    with pytest.raises(KeyError):
        await db.update_segment_text(9999, "hello", expected_text="")


@pytest.mark.asyncio
async def test_update_note_missing_raises(db):
    with pytest.raises(KeyError):
        await db.update_note(9999, "content")


@pytest.mark.asyncio
async def test_delete_note_missing_raises(db):
    with pytest.raises(KeyError):
        await db.delete_note(9999)


# ── GH#9057: schema migration table exists and tracks version ─────────────────


@pytest.mark.asyncio
async def test_migration_table_exists_and_version_recorded(tmp_path):
    import aiosqlite

    db_path = str(tmp_path / "migrate_test.db")
    d = Database(db_path)
    await d.connect()
    await d.close()

    async with aiosqlite.connect(db_path) as conn:
        cur = await conn.execute("SELECT version FROM _schema_migrations ORDER BY version")
        versions = [row[0] for row in await cur.fetchall()]
    assert versions == [version for version, _sql in MIGRATIONS]


@pytest.mark.asyncio
async def test_migration_idempotent_on_reconnect(tmp_path):
    db_path = str(tmp_path / "idempotent.db")
    for _ in range(3):
        d = Database(db_path)
        await d.connect()
        await d.close()

    import aiosqlite

    async with aiosqlite.connect(db_path) as conn:
        cur = await conn.execute("SELECT version FROM _schema_migrations ORDER BY version")
        versions = [row[0] for row in await cur.fetchall()]
    assert versions == [version for version, _sql in MIGRATIONS]  # each recorded exactly once


# ── GH#9058: close() uses is not None ────────────────────────────────────────


@pytest.mark.asyncio
async def test_close_idempotent(tmp_path):
    d = Database(str(tmp_path / "close_test.db"))
    await d.connect()
    await d.close()
    await d.close()  # second close must not raise


# ── GH#9059: list methods support limit/offset ────────────────────────────────


@pytest.mark.asyncio
async def test_list_projects_pagination(db):
    for i in range(5):
        await db.create_project(f"P{i}", "", user_id="u1")
    page1 = await db.list_projects(user_id="u1", limit=2, offset=0)
    page2 = await db.list_projects(user_id="u1", limit=2, offset=2)
    assert len(page1) == 2
    assert len(page2) == 2
    assert {r["name"] for r in page1}.isdisjoint({r["name"] for r in page2})


@pytest.mark.asyncio
async def test_list_recordings_pagination(db):
    pid = await db.create_project("P", "", user_id="u1")
    for i in range(5):
        await db.create_recording(pid, f"f{i}.wav", f"/tmp/f{i}.wav", user_id="u1")
    page1 = await db.list_recordings(pid, limit=2, offset=0)
    page2 = await db.list_recordings(pid, limit=2, offset=2)
    assert len(page1) == 2
    assert len(page2) == 2
    assert {r["filename"] for r in page1}.isdisjoint({r["filename"] for r in page2})


@pytest.mark.asyncio
async def test_list_segments_pagination(db):
    pid = await db.create_project("P", "", user_id="u1")
    rid = await db.create_recording(pid, "f.wav", "/tmp/f.wav", user_id="u1")
    for i in range(5):
        await db.create_segment(rid, None, float(i), float(i + 1), f"text{i}")
    page1 = await db.list_segments(rid, limit=2, offset=0)
    page2 = await db.list_segments(rid, limit=2, offset=2)
    assert len(page1) == 2
    assert len(page2) == 2


@pytest.mark.asyncio
async def test_failed_setup_closes_conn_and_retry_succeeds(tmp_path, monkeypatch):
    d = Database(str(tmp_path / "retry.db"))
    closed = []
    real_close = aiosqlite.Connection.close

    async def tracking_close(self):
        closed.append(self)
        await real_close(self)

    async def boom(self):
        raise RuntimeError("migration failed")

    monkeypatch.setattr(aiosqlite.Connection, "close", tracking_close)
    monkeypatch.setattr(Database, "_run_migrations", boom)
    with pytest.raises(RuntimeError, match="migration failed"):
        await d.connect()
    assert d._conn is None
    assert len(closed) == 1
    monkeypatch.undo()
    try:
        await d.connect()
        assert d._conn is not None
    finally:
        await d.close()  # a failing assert must not leak the worker thread (#13861)


@pytest.mark.asyncio
async def test_close_failure_does_not_mask_setup_error(tmp_path, monkeypatch):
    d = Database(str(tmp_path / "mask.db"))
    leaked = []
    real_close = aiosqlite.Connection.close

    async def boom(self):
        raise RuntimeError("migration failed")

    async def bad_close(self):
        leaked.append(self)
        raise OSError("close failed")

    monkeypatch.setattr(Database, "_run_migrations", boom)
    monkeypatch.setattr(aiosqlite.Connection, "close", bad_close)
    try:
        with pytest.raises(RuntimeError, match="migration failed"):
            await d.connect()
        assert d._conn is None
    finally:
        # The patched close never closed the real connection; its worker thread is non-daemon (#13861).
        for conn in leaked:
            await real_close(conn)
        await d.close()


@pytest.mark.asyncio
async def test_get_transcriber_db_concurrent_first_calls_share_one_connection(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_DB_PATH", str(tmp_path / "single.db"))
    monkeypatch.setattr(tdb, "_db_instance", None)
    monkeypatch.setattr(tdb, "_db_lock", asyncio.Lock())  # a fresh lock per loop: rerun-safe
    opened = []
    real_connect = Database.connect

    async def counting_connect(self):
        opened.append(self)
        await asyncio.sleep(0)  # yield so a lock-less impl would interleave
        await real_connect(self)

    monkeypatch.setattr(Database, "connect", counting_connect)
    try:
        results = await asyncio.gather(*(tdb.get_transcriber_db() for _ in range(5)))
        assert len({id(r) for r in results}) == 1
        assert len(opened) == 1
    finally:
        await tdb.close_transcriber_db()
