# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An old transcriber store is copied into the data dir only behind an approval (#23526, #17038)."""

import pathlib
import sqlite3
import types
import uuid

import pytest

from models.approval import ApprovalComment
from services import transcriber_store_relocation_action as action
from services.audit.taxonomy import AuditAction
from services.transcriber_store_transfer import StoreRelocationRefused, copy_store
from testkit.fake_async_session import FakeAsyncSession

_BACKEND = pathlib.Path(__file__).resolve().parent.parent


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


def test_only_the_approved_handler_copies_a_store():
    """``copy_store`` has one production caller: the post-approval handler."""
    callers = {
        p.name
        for p in _BACKEND.rglob("*.py")
        if "copy_store(" in p.read_text(encoding="utf-8") and not p.name.endswith("_test.py")
    }
    assert callers == {"transcriber_store_transfer.py", "transcriber_store_relocation_action.py"}


@pytest.mark.asyncio
async def test_an_approved_relocation_copies_rewrites_and_leaves_the_old_store(stores):
    before = _tree(stores.old)
    session = FakeAsyncSession()
    await action.execute_transcriber_store_relocate(_approval(stores), session)
    assert _tree(stores.old) == before  # copied, never moved or deleted
    assert _read(stores.new / "uploads" / "a.wav") == b"audio"
    conn = sqlite3.connect(str(stores.new / "transcriber.db"))
    paths = sorted(r[0] for r in conn.execute("SELECT filepath FROM recordings"))
    conn.close()
    assert paths == ["/elsewhere/b.wav", str(stores.new / "uploads" / "a.wav")]
    assert [type(a) for a in session.added] == [ApprovalComment] and session.commits == 1
    assert stores.audits[0][:2] == (AuditAction.TRANSCRIBER_STORE_RELOCATE.value, "success")


@pytest.mark.asyncio
async def test_a_used_destination_is_refused_and_recorded(stores):
    stores.new.mkdir(parents=True)
    _write(stores.new / "keep.wav", b"x")
    session = FakeAsyncSession()
    with pytest.raises(StoreRelocationRefused):
        await action.execute_transcriber_store_relocate(_approval(stores), session)
    assert _read(stores.new / "keep.wav") == b"x"
    assert len(session.added) == 1 and stores.audits[0][1] == "failed"


def test_an_empty_store_the_backend_created_is_set_aside_not_deleted(stores):
    stores.new.mkdir(parents=True)
    conn = sqlite3.connect(str(stores.new / "transcriber.db"))
    conn.execute("CREATE TABLE recordings (id INTEGER PRIMARY KEY, filepath TEXT NOT NULL)")
    conn.commit()
    conn.close()
    copy_store(stores.old, stores.new)
    assert (stores.new / "uploads" / "a.wav").exists()
    assert (stores.new.with_name("transcriber.unused-store") / "transcriber.db").exists()
