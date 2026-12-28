# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23526: a relocation run that failed keeps the record it owes through a restart, and writes it once."""

import asyncio
import types
import uuid
from unittest.mock import AsyncMock

import pytest

from models.approval import ApprovalComment
from services import transcriber_owed_records as owed
from services import transcriber_store_relocation_action as action
from testkit.fake_async_session import FakeAsyncSession, FakeResult
from transcriber import store_relocation_proposal as proposal

_BODY = "Transcriber store relocation did NOT run: StoreRelocationRefused"


class _Database:
    """The comments that were committed, seen by every session."""

    def __init__(self, approval):
        self.approval, self.comments, self.up = approval, {}, True

    def session(self):
        database = self

        class _Session(FakeAsyncSession):
            async def commit(self):
                if not database.up:
                    raise RuntimeError("database is away")
                database.comments.update({comment.id: comment for comment in self.added})

        def _get(entity, ident):
            if entity is ApprovalComment:
                return database.comments.get(ident)
            return database.approval if ident == database.approval.id else None

        return _Session(on_get=_get)


class _Scope:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *_exc):
        return False


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A backend whose database and audit store can be switched off, and an audit trail that keeps rows."""
    folder = tmp_path / "owed"
    monkeypatch.setattr(owed, "_owed_dir", lambda: folder)
    monkeypatch.setattr(proposal, "transcriber_data_dir", lambda: tmp_path / "no-copy")
    approval = types.SimpleNamespace(id=uuid.uuid4(), decided_by_user="admin")
    database = _Database(approval)
    state = types.SimpleNamespace(approval=approval, database=database, audit_up=False, rows=[], later=[])

    async def audit(_operation, result="success", **details):
        await asyncio.sleep(0)  # others get to run while this one writes
        if state.audit_up:
            state.rows.append(types.SimpleNamespace(details=details["details"], result=result))
        return state.audit_up

    async def query(**kwargs):
        return [row for row in state.rows if row.result == kwargs["result"]]

    async def approval_of(_db, _approval_id):
        return approval

    monkeypatch.setattr(action, "audit_log", audit)
    monkeypatch.setattr(action, "get_audit_logger", AsyncMock(return_value=types.SimpleNamespace(query=query)))
    monkeypatch.setattr(proposal, "load_approval", approval_of)
    monkeypatch.setattr(action, "_record_later", state.later.append)
    monkeypatch.setattr(
        "user_management.database.get_async_session_factory", lambda: lambda: _Scope(database.session())
    )
    return state


async def _run(world) -> None:
    await action.record_run_or_retry(world.approval, world.database.session(), ok=False, body=_BODY)


@pytest.mark.asyncio
@pytest.mark.parametrize("comment_stored", [True, False], ids=["audit row lost", "both lost"])
async def test_a_failed_run_is_recorded_after_a_restart_and_only_once(world, comment_stored):
    world.database.up = comment_stored
    await _run(world)
    assert [record.body for record in owed.owed_records()] == [_BODY]

    world.audit_up = world.database.up = True
    await proposal.recover_run_record()
    await proposal.recover_run_record()

    assert [(row.result, row.details["outcome"]) for row in world.rows] == [("failed", _BODY)]
    assert [comment.body for comment in world.database.comments.values()] == [_BODY]
    assert owed.owed_records() == []


@pytest.mark.asyncio
async def test_a_retry_still_running_and_a_recovery_write_the_record_once(monkeypatch, world):
    await _run(world)
    (record,) = owed.owed_records()
    world.audit_up = True
    monkeypatch.setattr(action, "_RETRY_FIRST_SECONDS", 0)

    retries = [action._record_until_stored(record), action._record_until_stored(record)]
    await asyncio.wait_for(asyncio.gather(*retries, proposal.recover_run_record()), 5)

    assert len(world.rows) == 1 and len(world.database.comments) == 1
    assert owed.owed_records() == []


@pytest.mark.asyncio
async def test_two_runs_with_the_same_text_are_two_records(world):
    await _run(world)
    await _run(world)
    assert len(owed.owed_records()) == 2

    world.audit_up = True
    await proposal.recover_run_record()

    assert len(world.rows) == 2 and len({row.details["run_id"] for row in world.rows}) == 2
    assert len(world.database.comments) == 2


@pytest.mark.asyncio
async def test_a_record_that_still_cannot_be_written_is_kept_and_tried_again(world):
    await _run(world)
    world.later.clear()
    await proposal.recover_run_record()
    assert [record.body for record in owed.owed_records()] == [_BODY]
    assert [record.body for record in world.later] == [_BODY]


def test_a_record_another_holder_writes_is_left_to_it(world):
    record = owed.OwedRecord(owed.new_run_id(), "a", False, _BODY)
    owed.save_owed_record(record)
    with owed.claimed_owed_record(record) as first, owed.claimed_owed_record(record) as second:
        assert (first, second) == (owed.CLAIMED, owed.HELD)
        owed.forget_owed_record(record)
    with owed.claimed_owed_record(record) as after:
        assert after == owed.GONE


@pytest.mark.asyncio
async def test_a_record_with_an_unusable_approval_id_gets_its_audit_row(monkeypatch, world):
    record = owed.OwedRecord(owed.new_run_id(), "not-an-id", True, "Copied the store again")
    owed.save_owed_record(record)
    world.audit_up = True
    monkeypatch.setattr(action, "_RETRY_FIRST_SECONDS", 0)

    await asyncio.wait_for(action._record_until_stored(record), 5)

    assert [row.details["outcome"] for row in world.rows] == ["Copied the store again"]
    assert owed.owed_records() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "rebuilt"), [("Copied the store again", True), ("Staged 3 files", False)])
async def test_only_the_record_of_the_staging_itself_stops_its_rebuilding(monkeypatch, world, body, rebuilt):
    owed.save_owed_record(owed.OwedRecord(owed.new_run_id(), str(world.approval.id), True, body))
    world.audit_up = True
    record = AsyncMock()
    monkeypatch.setattr(proposal, "is_staged", lambda _new: True)
    monkeypatch.setattr(proposal, "staged_approval_id", lambda _new: str(world.approval.id))
    monkeypatch.setattr(proposal, "_success_audited", AsyncMock(return_value=False))
    monkeypatch.setattr(proposal, "record_run_or_retry", record)
    monkeypatch.setattr(FakeAsyncSession, "execute", AsyncMock(return_value=FakeResult([])))

    await proposal.recover_run_record()

    assert record.await_count == int(rebuilt)
