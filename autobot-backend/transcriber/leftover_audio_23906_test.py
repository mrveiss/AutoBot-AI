# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23906: audio that no recording names is listed for a person, and removed only when approved and still so."""

import asyncio
import os
import sqlite3
import threading
import types
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from models.approval import ApprovalStatus
from services import approval_execution
from services import transcriber_leftover_audio_action as action
from services.transcriber_store_transfer import STAGING_SUFFIX, UNUSED_SUFFIX
from testkit.fake_async_session import FakeAsyncSession
from transcriber import leftover_audio_proposal as proposal
from transcriber import leftover_references as references
from transcriber.database import Database

_LEFT, _KEPT, _LISTED = (f"{letter * 32}.wav" for letter in "abc")
_FAR = f"{'f' * 32}.wav"


_USERS = "user_7/recordings/0f8fad5b-d9cb-469f-a165-70867728950e.wav"


def _write(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"audio")


@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    """A store with one leftover, one file a recording names and one already listed for removal."""
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_LEFTOVER_MIN_AGE_SECONDS", "0")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    for name in (_LEFT, _KEPT, _LISTED, "notes.txt", f".{_LEFT}.part"):
        _write(uploads / name)
    for module in (action, proposal):
        monkeypatch.setattr(module, "get_upload_base_dir", lambda: uploads)
    other = tmp_path / "other.db"
    monkeypatch.setattr(references, "transcriber_db_path", lambda: tmp_path / "t.db")
    monkeypatch.setattr(references, "known_database_paths", lambda: [tmp_path / "t.db", other])
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    project_id = await db.create_project("P", "", "u1")
    await db.create_recording(project_id, "a", str(uploads / _KEPT), "u1")
    listed = await db.create_recording(project_id, "c", str(uploads / _LISTED), "u1")
    await db.delete_recording(listed)  # deleted, its file still listed for removal
    yield types.SimpleNamespace(db=db, uploads=uploads, project_id=project_id, other=other)
    await db.close()


def _gate(monkeypatch, pending=(), refused=()):
    """The approval gate, with the contexts of earlier requests; returns what was created."""
    created = []

    async def standing(_db, _by, _action, *, statuses):
        return list(pending if statuses == (ApprovalStatus.PENDING.value,) else refused)

    async def create(_db, _service, **kwargs):
        created.append(kwargs)
        return types.SimpleNamespace(id="gate")

    monkeypatch.setattr(proposal, "standing_contexts", standing)
    monkeypatch.setattr(proposal, "create_proposal_or_none", create)
    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", lambda _db: None)
    scope = FakeAsyncSession()
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: scope)
    return created


async def _approve(names):
    approval = types.SimpleNamespace(id="gate", context={"files": names}, decided_by_user="admin")
    recorded = AsyncMock()
    with patch.object(action, "record_cleanup_outcome", recorded):
        await action.execute_leftover_audio_removal(approval, FakeAsyncSession())
    return recorded.await_args.kwargs


@pytest.mark.asyncio
async def test_only_what_nothing_names_is_listed_and_nothing_is_removed(store, monkeypatch):
    created = _gate(monkeypatch)
    assert await proposal.propose_leftover_audio() == "gate"
    assert created[0]["context"]["files"] == [_LEFT] and str(store.uploads) not in created[0]["description"]
    assert len(list(store.uploads.iterdir())) == 5


def test_the_removal_is_server_only_and_admin_only():
    assert approval_execution.is_server_only_action(action.LEFTOVER_AUDIO_ACTION)
    assert approval_execution.action_needs_elevated_approver(action.LEFTOVER_AUDIO_ACTION)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["pending", "refused"])
async def test_no_second_request_while_one_waits_or_after_a_refusal(store, monkeypatch, state):
    created = _gate(monkeypatch, **{state: [{"files": [_LEFT]}]})
    assert await proposal.propose_leftover_audio() is None
    assert created == []


@pytest.mark.asyncio
async def test_a_file_changed_recently_is_not_listed(store, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_LEFTOVER_MIN_AGE_SECONDS", "3600")
    created = _gate(monkeypatch)
    assert await proposal.propose_leftover_audio() is None
    assert created == []


@pytest.mark.asyncio
async def test_an_approval_removes_the_leftover_and_records_it(store):
    outcome = await _approve([_LEFT])
    assert not (store.uploads / _LEFT).exists() and outcome["done"] is True
    assert outcome["reason"] == "1 removed"


@pytest.mark.asyncio
async def test_a_removal_cancelled_midway_is_still_recorded(monkeypatch):
    started, go_on = threading.Event(), threading.Event()

    def remove(_names):
        started.set()
        assert go_on.wait(5)
        return Counter({None: 1})

    recorded = AsyncMock()
    monkeypatch.setattr(action, "_remove_all", remove)
    monkeypatch.setattr(action, "record_cleanup_outcome", recorded)
    approval = types.SimpleNamespace(id="gate", context={"files": [_LEFT]})
    removal = asyncio.ensure_future(action.execute_leftover_audio_removal(approval, FakeAsyncSession()))
    assert await asyncio.to_thread(started.wait, 5)
    removal.cancel()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await removal
    assert recorded.await_args.kwargs["reason"] == "1 removed"


@pytest.mark.asyncio
async def test_at_approval_each_file_is_looked_at_again(store, tmp_path, monkeypatch):
    link, outside = f"{'d' * 32}.wav", tmp_path / f"{'e' * 32}.wav"
    _write(outside)
    os.symlink(outside, store.uploads / link)
    await store.db.create_recording(store.project_id, "b", str(store.uploads / _LEFT), "u1")  # named since
    outcome = await _approve([_LEFT, _KEPT, _LISTED, link, f"../{outside.name}", "notes.txt"])
    assert outside.exists() and len(list(store.uploads.iterdir())) == 6
    assert outcome["reason"].startswith("0 removed")


@pytest.mark.asyncio
async def test_a_file_changed_since_the_request_is_kept(store, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_LEFTOVER_MIN_AGE_SECONDS", "3600")
    await _approve([_LEFT])
    assert (store.uploads / _LEFT).exists()


def _database(path: Path, filepath: str | None) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE recordings (id INTEGER PRIMARY KEY, filepath TEXT NOT NULL)")
    if filepath:
        conn.execute("INSERT INTO recordings (filepath) VALUES (?)", (filepath,))
    conn.commit()
    conn.close()


@pytest.mark.asyncio
async def test_a_file_only_another_database_names_is_not_listed_or_removed(store, monkeypatch):
    _database(store.other, f"/elsewhere/{_LEFT}")
    before = store.other.stat().st_mtime_ns
    created = _gate(monkeypatch)
    assert await proposal.propose_leftover_audio() is None and created == []
    await _approve([_LEFT])
    assert (store.uploads / _LEFT).exists() and store.other.stat().st_mtime_ns == before


@pytest.mark.asyncio
async def test_another_database_that_cannot_be_read_stops_both(store, monkeypatch):
    _write(store.other)  # not a database
    created = _gate(monkeypatch)
    assert await proposal.propose_leftover_audio() is None and created == []
    outcome = await _approve([_LEFT])
    assert (store.uploads / _LEFT).exists() and outcome["done"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("there", [False, True], ids=["missing", "holds no recording"])
async def test_a_missing_or_empty_database_in_use_stops_both(store, tmp_path, monkeypatch, there):
    empty = tmp_path / "empty.db"
    if there:
        _database(empty, None)
    monkeypatch.setattr(references, "transcriber_db_path", lambda: empty)
    created = _gate(monkeypatch)
    assert await proposal.propose_leftover_audio() is None and created == []
    await _approve([_LEFT])
    assert (store.uploads / _LEFT).exists() and empty.exists() is there  # never created


@pytest.mark.asyncio
async def test_a_users_folder_is_listed_and_no_link_is_followed(store, tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "recordings" / _FAR)
    _write(store.uploads / _USERS)
    os.symlink(elsewhere, store.uploads / "user_8")
    created = _gate(monkeypatch)
    assert await proposal.propose_leftover_audio() == "gate"
    assert created[0]["context"]["files"] == sorted([_LEFT, _USERS])

    linked = f"user_8/recordings/{_FAR}"
    await _approve([_USERS, linked])
    assert not (store.uploads / _USERS).exists() and (elsewhere / "recordings" / _FAR).exists()


def test_every_place_a_store_can_be_is_read(tmp_path, monkeypatch):
    """The other tests replace this list; a place missing from it would offer files that a store still needs."""
    data, base, chosen = tmp_path / "data", tmp_path / "base", tmp_path / "chosen"
    paths = types.SimpleNamespace(data_path=data, resolve=lambda relative: base / relative)
    monkeypatch.setattr(references, "config", types.SimpleNamespace(path=paths))
    monkeypatch.setattr(references, "transcriber_data_dir", lambda: chosen)
    monkeypatch.setattr(references, "legacy_data_dir", lambda: base / "data/transcriber")
    monkeypatch.setattr(references, "active_store_dir", lambda: base / "data/transcriber")
    monkeypatch.setattr(references, "transcriber_db_path", lambda: tmp_path / "placed.db")
    default = data / references.TRANSCRIBER_DATA_SUBDIR
    stores = [base / "data/transcriber"]
    for new in (chosen, default):
        stores += [new, new.with_name(new.name + STAGING_SUFFIX), new.with_name(new.name + UNUSED_SUFFIX)]
    expected = {store / references.TRANSCRIBER_DB_NAME for store in stores}
    expected |= {tmp_path / "placed.db", base / "data/transcriber.db"}
    assert set(references.known_database_paths()) == {path.resolve() for path in expected}
