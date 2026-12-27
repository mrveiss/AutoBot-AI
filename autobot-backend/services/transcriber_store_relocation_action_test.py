# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An old transcriber store is staged only behind an approval and takes effect at the next start (#23526)."""

import asyncio
import fcntl
import logging
import os
import pathlib
import re
import sqlite3
import types
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import OperationalError, PendingRollbackError

from autobot_shared.testfile_names import is_test_filename
from models.approval import Approval, ApprovalComment
from services import transcriber_store_relocation_action as action
from services import transcriber_store_transfer as transfer
from services.audit.taxonomy import AuditAction
from services.transcriber_owed_records import OwedRecord, comment_id, new_run_id, save_owed_record
from services.transcriber_store_transfer import (
    StoreRelocationRefused,
    apply_staged_store,
    refresh_staged_store,
    stage_store,
    staged_approval_id,
)
from testkit.fake_async_session import FakeAsyncSession
from transcriber import upload_security

_BACKEND = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def kept_records(tmp_path_factory, monkeypatch):
    """Relocation records owed to an approval are kept in a directory of the test's own."""
    folder = tmp_path_factory.mktemp("owed")
    monkeypatch.setattr("services.transcriber_owed_records._owed_dir", lambda: folder)
    return folder


def _owe(approval) -> OwedRecord:
    record = OwedRecord(new_run_id(), str(approval.id), True, "copied")
    save_owed_record(record)
    return record


def _make_old_store(old: pathlib.Path) -> None:
    (old / "uploads").mkdir(parents=True)
    (old / "uploads" / "a.wav").write_bytes(b"audio")
    conn = sqlite3.connect(str(old / "transcriber.db"))
    conn.execute("CREATE TABLE recordings (id INTEGER PRIMARY KEY, filepath TEXT NOT NULL)")
    conn.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY)")
    conn.executemany(
        "INSERT INTO recordings (filepath) VALUES (?)",
        [(str(old / "uploads" / "a.wav"),), ("/elsewhere/b.wav",)],
    )
    conn.commit()
    conn.close()


def _tree(root: pathlib.Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def stores(tmp_path, monkeypatch):
    old, new = tmp_path / "data" / "transcriber", tmp_path / "state" / "transcriber"
    _make_old_store(old)
    monkeypatch.delenv("TRANSCRIBER_DATA_DIR", raising=False)
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_DB_PATH", raising=False)
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: "")
    monkeypatch.setattr(action, "transcriber_data_dir", lambda: new)
    paths = types.SimpleNamespace(resolve=lambda _rel: old)
    monkeypatch.setattr(action, "config", types.SimpleNamespace(path=paths))
    audits = []

    async def _audit(op, result="success", **kwargs):
        audits.append((op, result, kwargs))
        return True

    monkeypatch.setattr(action, "audit_log", _audit)
    return types.SimpleNamespace(old=old, new=new, audits=audits)


def _approval(stores, **context):
    ctx = {"action": action.ACTION, "old": str(stores.old), "new": str(stores.new)} | context
    return types.SimpleNamespace(id=uuid.uuid4(), context=ctx, decided_by_user="admin")


@pytest.mark.asyncio
async def test_a_proposal_alone_copies_and_rewrites_nothing(stores):
    """No approval record reaches the handler: the pending check and a forged context change nothing on disk."""
    before = _tree(stores.old)
    assert action.pending_relocation() == (stores.old, stores.new)
    session = FakeAsyncSession()
    with pytest.raises(StoreRelocationRefused):
        await action.execute_transcriber_store_relocate(_approval(stores, new=str(stores.new / "elsewhere")), session)
    assert not stores.new.exists() and _tree(stores.old) == before
    assert [type(a) for a in session.added] == [ApprovalComment]
    assert stores.audits[0][:2] == (AuditAction.TRANSCRIBER_STORE_RELOCATE.value, "failed")


def _read(path: pathlib.Path) -> bytes:
    """Read a fixture file outside the async test body (#7444)."""
    return path.read_bytes()


def _write(path: pathlib.Path, data: bytes) -> None:
    """Write a fixture file outside the async test body (#7444)."""
    path.write_bytes(data)


def test_only_the_approved_handler_stages_a_store():
    """``stage_store`` has one production caller: the post-approval handler."""
    callers = {
        p.name
        for p in _BACKEND.rglob("*.py")
        if re.search(r"\bstage_store\b", p.read_text(encoding="utf-8")) and not is_test_filename(p.name)
    }
    assert callers == {"transcriber_store_transfer.py", "transcriber_store_relocation_action.py"}


def _live_empty_store(new: pathlib.Path) -> None:
    """What a running backend leaves at the new location: its empty database, nothing else."""
    new.mkdir(parents=True)
    conn = sqlite3.connect(str(new / "transcriber.db"))
    conn.execute("CREATE TABLE recordings (id INTEGER PRIMARY KEY, filepath TEXT NOT NULL)")
    conn.commit()
    conn.close()


def _staging(stores) -> pathlib.Path:
    return stores.new.with_name("transcriber.relocating")


@pytest.mark.asyncio
async def test_an_approved_relocation_stages_verifies_and_does_not_swap(stores):
    before = _tree(stores.old)
    _live_empty_store(stores.new)  # the running backend holds this one open
    live_before = _tree(stores.new)
    session = FakeAsyncSession()
    await action.execute_transcriber_store_relocate(_approval(stores), session)
    assert _tree(stores.old) == before  # copied, never moved or deleted
    assert _tree(stores.new) == live_before  # the live destination is not touched while the process runs
    assert not stores.new.with_name("transcriber.unused-store").exists()
    staging = _staging(stores)
    assert (staging / ".relocation-staged").is_file() and _read(staging / "uploads" / "a.wav") == b"audio"
    conn = sqlite3.connect(str(staging / "transcriber.db"))
    paths = sorted(r[0] for r in conn.execute("SELECT filepath FROM recordings"))
    conn.close()
    assert paths == ["/elsewhere/b.wav", str(stores.new / "uploads" / "a.wav")]
    assert [type(a) for a in session.added] == [ApprovalComment] and session.commits == 1
    assert "next backend start" in session.added[0].body
    assert stores.audits[0][:2] == (AuditAction.TRANSCRIBER_STORE_RELOCATE.value, "success")
    assert action.pending_relocation() is None  # staged: not proposed again while it waits for the restart


@pytest.mark.asyncio
async def test_a_used_destination_is_refused_and_recorded(stores):
    stores.new.mkdir(parents=True)
    _write(stores.new / "keep.wav", b"x")
    session = FakeAsyncSession()
    with pytest.raises(StoreRelocationRefused):
        await action.execute_transcriber_store_relocate(_approval(stores), session)
    assert _read(stores.new / "keep.wav") == b"x"
    assert len(session.added) == 1 and stores.audits[0][1] == "failed"


class _Boom(Exception):
    """Not one of the failures the transfer names: still recorded, then re-raised."""


@pytest.mark.asyncio
async def test_an_unexpected_failure_is_recorded_then_reraised(stores, monkeypatch):
    def _explode(_old, _new, _approval_id):
        raise _Boom("disk gremlin")

    monkeypatch.setattr(action, "stage_store", _explode)
    session = FakeAsyncSession()
    with pytest.raises(_Boom):
        await action.execute_transcriber_store_relocate(_approval(stores), session)
    assert len(session.added) == 1 and stores.audits[0][1] == "failed"


@pytest.mark.asyncio
async def test_a_failing_comment_does_not_skip_the_audit(stores):
    await action.execute_transcriber_store_relocate(
        _approval(stores), FakeAsyncSession(commit_error=RuntimeError("commit failed"))
    )
    assert [a[1] for a in stores.audits] == ["success"]


class _ExpiringApproval:
    """After a failed flush SQLAlchemy cannot read the loaded row until the session is rolled back and refreshed."""

    def __init__(self, stores):
        self.id, self.expired, self._context = uuid.uuid4(), False, _approval(stores).context

    def __getattribute__(self, name):
        if name in ("id", "context", "decided_by_user") and object.__getattribute__(self, "__dict__").get("expired"):
            raise PendingRollbackError("rolled back due to a previous exception during flush")
        return object.__getattribute__(self, name)

    @property
    def context(self):
        return self._context

    @property
    def decided_by_user(self):
        return "admin"


class _FailingSession(FakeAsyncSession):
    def __init__(self, approval):
        super().__init__()
        self._approval = approval

    async def commit(self) -> None:
        self._approval.expired = True
        raise OperationalError("INSERT", {}, Exception("read-only"))

    async def refresh(self, instance, attribute_names=None, with_for_update=None) -> None:
        assert self.rollbacks == 1  # the failed transaction has to end first
        instance.expired = False


@pytest.mark.asyncio
async def test_a_comment_that_fails_on_write_keeps_the_audit_and_the_approval_readable(stores, monkeypatch):
    owed = []
    monkeypatch.setattr(action, "_record_later", lambda record: owed.append(record.approval_id))
    approval = _ExpiringApproval(stores)
    approval_id = str(approval.id)
    await action.execute_transcriber_store_relocate(approval, _FailingSession(approval))
    ((_, result, entry),) = stores.audits
    assert (result, entry["user_id"], entry["details"]["approval_id"]) == ("success", "admin", approval_id)
    assert str(approval.id) == approval_id  # the dispatcher reads it after the handler
    assert entry["durable"] is True  # the only record left: its row is awaited
    assert owed == [approval_id]  # the comment is still owed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "comment_fails,audit_stored,recorded",
    [(False, True, True), (False, False, False), (True, True, False), (True, False, False)],
)
async def test_a_run_counts_as_recorded_only_when_both_the_comment_and_the_audit_entry_are_stored(
    stores, monkeypatch, comment_fails, audit_stored, recorded
):
    async def _audit(*_args, **_kwargs):
        return audit_stored

    monkeypatch.setattr(action, "audit_log", _audit)
    session = FakeAsyncSession(commit_error=RuntimeError("commit failed") if comment_fails else None)
    approval = _approval(stores)
    assert await action.record_on_approval(approval, session, _owe(approval)) is recorded


@pytest.mark.asyncio
async def test_completing_a_record_writes_only_the_missing_part(stores, monkeypatch):
    answers, audits = [False, True], []

    async def _audit(*_args, **_kwargs):
        audits.append(1)
        return answers.pop(0)

    monkeypatch.setattr(action, "audit_log", _audit)
    monkeypatch.setattr(action, "audit_holds", AsyncMock(return_value=False))
    approval, first = _approval(stores), FakeAsyncSession()
    record = _owe(approval)

    assert await action.record_on_approval(approval, first, record) is False
    second = FakeAsyncSession(rows={(ApprovalComment, comment_id(record)): first.added[0]})
    assert await action.record_on_approval(approval, second, record) is True
    assert (len(first.added), len(second.added), len(audits)) == (1, 0, 2)


@pytest.mark.asyncio
async def test_a_record_that_is_still_owed_is_tried_until_it_is_complete(stores, monkeypatch):
    approval, answers = _approval(stores), [False, True]

    def _get(entity, ident):
        return approval if entity is Approval else next((c for c in session.added if c.id == ident), None)

    session = FakeAsyncSession(on_get=_get)
    monkeypatch.setattr(action, "audit_holds", AsyncMock(return_value=False))

    class _Scope:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *_exc):
            return False

    async def _audit(*_args, **_kwargs):
        return answers.pop(0)

    monkeypatch.setattr(action, "audit_log", _audit)
    monkeypatch.setattr(action, "_RETRY_FIRST_SECONDS", 0)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: _Scope)

    await asyncio.wait_for(action._record_until_stored(_owe(approval)), 5)

    assert answers == [] and len(session.added) == 1


def test_an_explicit_location_means_nothing_is_pending(stores, monkeypatch):
    assert action.pending_relocation() == (stores.old, stores.new)
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_DB_PATH", str(stores.new / "pinned.db"))
    assert action.pending_relocation() is None
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_DB_PATH")
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: str(stores.new / "up"))
    assert action.pending_relocation() is None


def test_startup_puts_a_verified_staging_into_an_unused_destination(stores):
    _live_empty_store(stores.new)
    stage_store(stores.old, stores.new)
    assert apply_staged_store(stores.new) is True
    assert (stores.new / "uploads" / "a.wav").read_bytes() == b"audio"
    assert (stores.new.with_name("transcriber.unused-store") / "transcriber.db").exists()  # set aside, not deleted
    assert not _staging(stores).exists() and (stores.new / ".relocation-staged").is_file()
    assert action.pending_relocation() is None  # a successful relocation is never proposed again


def test_startup_refuses_when_the_destination_got_rows_after_staging(stores, caplog):
    _live_empty_store(stores.new)
    stage_store(stores.old, stores.new)
    conn = sqlite3.connect(str(stores.new / "transcriber.db"))
    conn.execute("INSERT INTO recordings (filepath) VALUES ('/x.wav')")
    conn.commit()
    conn.close()
    before_new, before_staging = _tree(stores.new), _tree(_staging(stores))
    with caplog.at_level(logging.ERROR):
        assert apply_staged_store(stores.new) is False
    assert _tree(stores.new) == before_new and _tree(_staging(stores)) == before_staging
    assert str(stores.new) in caplog.text and str(_staging(stores)) in caplog.text


def test_a_swap_that_fails_after_the_set_aside_puts_the_destination_back(stores, monkeypatch):
    _live_empty_store(stores.new)
    stage_store(stores.old, stores.new)
    before_new = _tree(stores.new)
    real_rename = pathlib.Path.rename

    def _rename(self, target):
        if self.name.endswith(transfer.STAGING_SUFFIX):
            raise OSError("disk full")
        return real_rename(self, target)

    monkeypatch.setattr(pathlib.Path, "rename", _rename)
    with pytest.raises(OSError):
        apply_staged_store(stores.new)
    assert _tree(stores.new) == before_new and not stores.new.with_name("transcriber.unused-store").exists()
    assert (_staging(stores) / ".relocation-staged").is_file()  # still staged for the next start


def test_a_crashed_half_built_staging_is_rebuilt_and_only_it_is_removed(stores):
    staging = _staging(stores)
    staging.mkdir(parents=True)
    (staging / "partial.wav").write_bytes(b"half")  # no completion marker
    before_old = _tree(stores.old)
    stage_store(stores.old, stores.new)
    assert not (staging / "partial.wav").exists() and (staging / ".relocation-staged").is_file()
    assert _tree(stores.old) == before_old


def test_a_second_stager_is_refused_and_leaves_the_first_ones_copy_alone(stores):
    staging = _staging(stores)
    staging.mkdir(parents=True)
    (staging / "partial.wav").write_bytes(b"first handler is copying")  # no marker, but its owner is still alive
    stores.new.parent.mkdir(parents=True, exist_ok=True)
    held = os.open(stores.new.with_name(stores.new.name + transfer.STAGING_SUFFIX + ".lock"), os.O_RDWR | os.O_CREAT)
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        with pytest.raises(StoreRelocationRefused, match="in progress"):
            stage_store(stores.old, stores.new)
        assert (staging / "partial.wav").read_bytes() == b"first handler is copying"
    finally:
        os.close(held)
    stage_store(stores.old, stores.new)  # contrast: once the first stager is gone its leftover is rebuilt
    assert not (staging / "partial.wav").exists() and (staging / ".relocation-staged").is_file()


def test_a_verified_staging_is_not_staged_twice(stores):
    stage_store(stores.old, stores.new)
    with pytest.raises(StoreRelocationRefused, match="already staged"):
        stage_store(stores.old, stores.new)


def test_the_staged_database_holds_rows_that_were_only_in_the_wal(stores):
    (stores.old / "transcriber.db").unlink()
    live = sqlite3.connect(str(stores.old / "transcriber.db"))  # stays open: the WAL is never checkpointed
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("PRAGMA wal_autocheckpoint=0")
    live.execute("CREATE TABLE recordings (id INTEGER PRIMARY KEY, filepath TEXT NOT NULL)")
    live.execute("INSERT INTO recordings (filepath) VALUES ('/wal-only.wav')")
    live.commit()
    try:
        assert (stores.old / "transcriber.db-wal").stat().st_size > 0
        stage_store(stores.old, stores.new)
    finally:
        live.close()
    conn = sqlite3.connect(str(_staging(stores) / "transcriber.db"))
    rows = [r[0] for r in conn.execute("SELECT filepath FROM recordings")]
    conn.close()
    assert rows == ["/wal-only.wav"]


def test_a_marker_inside_the_old_store_never_makes_a_copy_look_staged(stores):
    (stores.old / ".relocation-staged").write_text("{}", encoding="utf-8")
    stage_store(stores.old, stores.new)
    staged = (_staging(stores) / ".relocation-staged").read_text(encoding="utf-8")
    assert staged != "{}" and '"recordings": 2' in staged  # the marker is ours, written after verification


def test_a_symbolic_link_in_the_old_store_refuses_the_staging(stores):
    (stores.old / "uploads" / "alias").symlink_to(stores.old / "uploads" / "a.wav")
    with pytest.raises(StoreRelocationRefused, match="alias"):
        stage_store(stores.old, stores.new)
    assert not _staging(stores).exists()


def test_a_used_destination_with_a_leftover_staging_is_neither_applied_nor_proposed(stores, caplog):
    _live_empty_store(stores.new)
    stage_store(stores.old, stores.new)
    conn = sqlite3.connect(str(stores.new / "transcriber.db"))
    conn.execute("INSERT INTO recordings (filepath) VALUES ('/x.wav')")
    conn.commit()
    conn.close()
    with caplog.at_level(logging.ERROR):
        assert apply_staged_store(stores.new) is False
    assert action.pending_relocation() is None  # the words say exactly this: nothing is proposed again
    assert "nothing is proposed again" in caplog.text
    with pytest.raises(StoreRelocationRefused, match="left as it is"):
        stage_store(stores.old, stores.new)
    assert (_staging(stores) / ".relocation-staged").is_file()  # our verified copy is kept, never the old store


def test_a_staging_without_the_marker_is_never_applied_at_startup(stores):
    staging = _staging(stores)
    staging.mkdir(parents=True)
    (staging / "partial.wav").write_bytes(b"half")
    assert apply_staged_store(stores.new) is False
    assert not stores.new.exists() and (staging / "partial.wav").exists()


def test_a_database_read_failure_is_not_an_empty_store(stores):
    """An unreadable destination DB must refuse the swap (CodeRabbit on #23538), not read as zero rows and be set aside."""
    _live_empty_store(stores.new)
    stage_store(stores.old, stores.new)
    (stores.new / "transcriber.db").write_bytes(b"not a sqlite database, " * 64)  # a real read failure, no fake
    before_new, before_staging = _tree(stores.new), _tree(_staging(stores))
    with pytest.raises(sqlite3.DatabaseError, match="not a database"):
        apply_staged_store(stores.new)
    assert _tree(stores.new) == before_new and _tree(_staging(stores)) == before_staging


def test_a_staging_directory_that_holds_the_old_store_is_refused_before_anything_is_deleted(tmp_path):
    """#23538 review: AUTOBOT_BASE_DIR=<new>.relocating made the staging cleanup delete the old store."""
    new = tmp_path / "transcriber"
    old = tmp_path / "transcriber.relocating" / "data" / "transcriber"
    _make_old_store(old)
    before = _tree(old)
    with pytest.raises(StoreRelocationRefused, match="overlap"):
        stage_store(old, new)
    assert _tree(old) == before  # the old store is untouched
    sibling = tmp_path / "elsewhere" / "transcriber"
    _make_old_store(sibling)
    stage_store(sibling, new)  # contrast: a sibling-directory relocation is staged
    assert (tmp_path / "transcriber.relocating" / ".relocation-staged").is_file()


def test_a_destination_inside_the_old_store_is_refused(tmp_path):
    old = tmp_path / "transcriber"
    _make_old_store(old)
    with pytest.raises(StoreRelocationRefused, match="overlap"):
        stage_store(old, old / "inner")


def test_a_refused_overlap_creates_no_directory_and_no_lock_file(tmp_path):
    """The overlap check runs before the staging lock, so a refusal leaves the filesystem exactly as it was."""
    old = tmp_path / "transcriber"
    _make_old_store(old)
    new = old / "deeper" / "transcriber"  # its parent does not exist yet; taking the lock would create it
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    with pytest.raises(StoreRelocationRefused, match="overlap"):
        stage_store(old, new)
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before


def test_a_staged_file_changed_after_staging_is_not_put_in_place(stores):
    stage_store(stores.old, stores.new)
    (_staging(stores) / "uploads" / "a.wav").write_bytes(b"other")  # same file count, same rows
    with pytest.raises(StoreRelocationRefused, match="hashes"):
        apply_staged_store(stores.new)
    assert not stores.new.exists() and _read(stores.old / "uploads" / "a.wav") == b"audio"


@pytest.mark.asyncio
async def test_approving_a_notice_about_two_stores_copies_nothing(stores):
    notice = _approval(stores, kind=action.KIND_SPLIT)
    with pytest.raises(action.StoreRelocationRefused):
        await action.execute_transcriber_store_relocate(notice, FakeAsyncSession())
    assert not _staging(stores).exists() and not stores.new.exists()


def test_a_staged_copy_names_its_request_until_and_after_it_is_in_place(stores):
    stage_store(stores.old, stores.new, "request-a")
    assert staged_approval_id(stores.new) == "request-a"
    assert refresh_staged_store(stores.old, stores.new) is not None
    assert staged_approval_id(stores.new) == "request-a"  # copied again at startup, still that request's
    assert apply_staged_store(stores.new) is True
    assert staged_approval_id(stores.new) == "request-a"


def test_a_staged_copy_from_before_names_no_request(stores):
    stage_store(stores.old, stores.new)
    assert staged_approval_id(stores.new) is None
