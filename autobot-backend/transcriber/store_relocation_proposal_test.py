# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup proposer raises one approval for an old store and never twice (#23526, #17038)."""

import pathlib
import types
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from models.approval import Approval
from services import approval_execution
from services import transcriber_store_relocation_action as action
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_result import FakeResult
from transcriber import store_relocation_proposal as proposal


@pytest.fixture(autouse=True)
def kept_records(tmp_path_factory, monkeypatch):
    """Relocation records owed to an approval are kept in a directory of the test's own."""
    folder = tmp_path_factory.mktemp("owed")
    monkeypatch.setattr("services.transcriber_owed_records._owed_dir", lambda: folder)
    proposal._recopy_records.clear()
    return folder


def test_importing_the_proposer_registers_the_handler():
    assert approval_execution.is_registered_action(action.ACTION)
    assert approval_execution.is_server_only_action(action.ACTION)


@pytest.mark.asyncio
async def test_no_old_store_means_no_proposal(monkeypatch):
    monkeypatch.setattr(proposal, "pending_relocation", lambda: None)
    assert await proposal.propose_store_relocation() is None


@pytest.mark.asyncio
async def test_a_pending_gate_is_reused_not_proposed_again(monkeypatch):
    old, new = pathlib.Path("/old"), pathlib.Path("/new")
    monkeypatch.setattr(proposal, "pending_relocation", lambda: (old, new))
    session = FakeAsyncSession(results=[FakeResult([("gate-1", "pending")])])
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    created = []

    class _Gate:
        def __init__(self, _db):
            pass

        async def create_approval(self, **kwargs):
            created.append(kwargs)
            return types.SimpleNamespace(id="new-gate")

    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", _Gate)
    assert await proposal.propose_store_relocation() == "gate-1"
    assert created == []
    session.results.append(FakeResult([]))
    assert await proposal.propose_store_relocation() == "new-gate"
    assert created[0]["context"] == {"action": action.ACTION, "old": "/old", "new": "/new"}


def _wire(monkeypatch, session):
    monkeypatch.setattr(proposal, "pending_relocation", lambda: (pathlib.Path("/old"), pathlib.Path("/new")))
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    created = []

    class _Gate:
        def __init__(self, _db):
            pass

        async def create_approval(self, **kwargs):
            created.append(kwargs)
            return types.SimpleNamespace(id="new-gate")

    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", _Gate)
    return created


@pytest.mark.asyncio
async def test_a_rejected_proposal_for_the_same_pair_is_not_raised_again(monkeypatch):
    session = FakeAsyncSession(results=[FakeResult([("gate-9", "rejected")])])
    created = _wire(monkeypatch, session)
    assert await proposal.propose_store_relocation() is None
    assert created == []


@pytest.mark.asyncio
async def test_the_dedup_query_matches_the_pair_and_both_statuses(monkeypatch):
    session = FakeAsyncSession(results=[FakeResult([])])
    _wire(monkeypatch, session)
    await proposal.propose_store_relocation()
    sql = str(session.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "rejected" in sql and "pending" in sql and "/old" in sql and "/new" in sql


@pytest.mark.asyncio
async def test_a_refused_copy_does_not_silence_the_notice_about_data_in_two_places(monkeypatch):
    session = FakeAsyncSession(results=[FakeResult([])])
    created = _wire(monkeypatch, session)
    monkeypatch.setattr(proposal, "pending_relocation", lambda: None)
    monkeypatch.setattr(proposal, "split_stores", lambda: (pathlib.Path("/old"), pathlib.Path("/new")))
    await proposal.propose_store_relocation()
    sql = str(session.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "'split'" in sql and created[0]["context"]["kind"] == "split"
    assert "'approved'" in sql  # an approved notice is answered; it is not raised at every start


@pytest.mark.asyncio
async def test_an_approved_notice_about_data_in_two_places_is_not_raised_again(monkeypatch):
    session = FakeAsyncSession(results=[FakeResult([("gate-3", "approved")])])
    created = _wire(monkeypatch, session)
    monkeypatch.setattr(proposal, "pending_relocation", lambda: None)
    monkeypatch.setattr(proposal, "split_stores", lambda: (pathlib.Path("/old"), pathlib.Path("/new")))
    assert await proposal.propose_store_relocation() is None
    assert created == []


@pytest.mark.asyncio
async def test_a_refused_notice_about_two_places_does_not_silence_one_about_an_emptied_store(monkeypatch):
    session = FakeAsyncSession(results=[FakeResult([])])
    created = _wire(monkeypatch, session)
    monkeypatch.setattr(proposal, "pending_relocation", lambda: None)
    monkeypatch.setattr(proposal, "split_stores", lambda: None)
    monkeypatch.setattr(proposal, "emptied_beside_old", lambda: (pathlib.Path("/old"), pathlib.Path("/new")))
    await proposal.propose_store_relocation()
    sql = str(session.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "'emptied'" in sql and "'split'" not in sql
    assert created[0]["context"]["kind"] == "emptied"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("comments", "audited", "written"),
    [
        ([], False, [set()]),
        ([("comment-1",)], False, [{"comment"}]),
        ([], True, [{"audit"}]),
        ([("comment-1",)], True, []),
    ],
)
async def test_the_parts_of_a_run_record_a_restart_lost_are_written_again(monkeypatch, comments, audited, written):
    records = []

    async def _named(_db, _approval_id):
        return types.SimpleNamespace(id="approval")

    async def _record(_approval, _db, record):
        assert record.ok and record.body.startswith("Staged")
        records.append(set(record.have))
        return True

    session = FakeAsyncSession(results=[FakeResult(comments)])
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    monkeypatch.setattr(proposal, "is_staged", lambda _new: True)
    monkeypatch.setattr(proposal, "load_approval", _named)
    monkeypatch.setattr(proposal, "_success_audited", AsyncMock(return_value=audited))
    monkeypatch.setattr(action, "record_on_approval", _record)

    await proposal.recover_run_record()
    assert records == written


@pytest.mark.asyncio
async def test_an_audit_row_is_found_by_the_approval_it_names(monkeypatch):
    def _entry(approval_id, outcome):
        return types.SimpleNamespace(details={"approval_id": approval_id, "outcome": outcome})

    entries = [_entry("7", "Staged 3 files"), _entry("9", "Copied the store again")]
    trail = types.SimpleNamespace(query=AsyncMock(return_value=entries))
    monkeypatch.setattr(action, "get_audit_logger", AsyncMock(return_value=trail))
    assert await proposal._success_audited(7) is True
    assert await proposal._success_audited(8) is False
    assert await proposal._success_audited(9) is False  # a later copy of the same approval, not the staging run


@pytest.mark.asyncio
async def test_the_staging_row_is_found_past_the_first_page_of_the_trail(monkeypatch):
    later = types.SimpleNamespace(details={"approval_id": "7", "outcome": "Copied the store again"})
    staging = types.SimpleNamespace(details={"approval_id": "7", "outcome": "Staged 3 files"})
    pages = [[later, later], [later, staging], [later, later], [later]]
    trail = types.SimpleNamespace(query=AsyncMock(side_effect=pages))
    monkeypatch.setattr(action, "get_audit_logger", AsyncMock(return_value=trail))
    monkeypatch.setattr(action, "_AUDIT_PAGE", 2)
    assert await proposal._success_audited(7) is True
    assert [call.kwargs["offset"] for call in trail.query.await_args_list] == [0, 2]
    assert await proposal._success_audited(7) is False  # the trail ends at a short page


@pytest.mark.asyncio
async def test_a_recovered_record_that_cannot_be_written_is_tried_again(monkeypatch):
    async def _named(_db, _approval_id):
        return types.SimpleNamespace(id="approval")

    later = []
    session = FakeAsyncSession(results=[FakeResult([])])
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    monkeypatch.setattr(proposal, "is_staged", lambda _new: True)
    monkeypatch.setattr(proposal, "load_approval", _named)
    monkeypatch.setattr(proposal, "_success_audited", AsyncMock(return_value=False))
    monkeypatch.setattr(action, "record_on_approval", AsyncMock(return_value=False))
    monkeypatch.setattr(action, "_record_later", lambda record: later.append((record.approval_id, record.ok)))
    await proposal.recover_run_record()
    assert later == [("approval", True)]


@pytest.mark.asyncio
async def test_recovery_of_a_copy_that_names_no_request_writes_nothing(monkeypatch):
    session = FakeAsyncSession(results=[FakeResult([("another-approved-request",)])])
    record = AsyncMock()
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    monkeypatch.setattr(proposal, "is_staged", lambda _new: True)
    monkeypatch.setattr(proposal, "staged_approval_id", lambda _new: None)
    monkeypatch.setattr(proposal, "record_run_or_retry", record)
    await proposal.recover_run_record()
    record.assert_not_awaited()
    assert session.statements == []


@pytest.mark.asyncio
async def test_with_no_copy_on_disk_nothing_is_recorded_again(monkeypatch, tmp_path):
    monkeypatch.setattr(proposal, "transcriber_data_dir", lambda: tmp_path)
    monkeypatch.setattr(proposal, "is_staged", lambda _new: False)
    session = FakeAsyncSession()
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    await proposal.recover_run_record()
    assert session.statements == []


class _Scope:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *_exc):
        return False


@pytest.mark.asyncio
async def test_a_racing_worker_that_loses_the_unique_index_returns_the_winner(monkeypatch):
    """CodeRabbit on #23538: the second of two concurrent proposers hits the partial unique index, not a duplicate."""
    session = FakeAsyncSession(results=[FakeResult([]), FakeResult([("gate-winner", "pending")])])
    _wire(monkeypatch, session)
    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", _Losing)
    assert await proposal.propose_store_relocation() == "gate-winner"
    assert session.rollbacks == 1


@pytest.mark.asyncio
async def test_an_integrity_error_with_no_winner_is_raised_not_swallowed(monkeypatch):
    """With no pending proposal after the rollback, the insert failed for another reason, which must surface."""
    session = FakeAsyncSession(results=[FakeResult([]), FakeResult([])])
    _wire(monkeypatch, session)
    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", _Broken)
    with pytest.raises(IntegrityError):
        await proposal.propose_store_relocation()
    assert session.rollbacks == 1


class _Losing:
    """An approval gate whose insert always violates a constraint."""

    def __init__(self, _db):
        pass

    async def create_approval(self, **_kwargs):
        index = "uq_approvals_pending_transcriber_store_relocate"
        raise IntegrityError("INSERT", {}, Exception(f'duplicate key value violates unique constraint "{index}"'))


class _Broken(_Losing):
    """An approval gate whose insert violates something other than a unique index."""

    async def create_approval(self, **_kwargs):
        raise IntegrityError("INSERT", {}, Exception("null value violates not-null constraint"))


def test_the_pair_index_is_in_a_migration_and_its_adoption_marker():
    from migrations import baseline

    migration = (
        pathlib.Path(__file__).resolve().parents[1]
        / "migrations/versions/20261221_135_approvals_pending_transcriber_store_relocate_unique.py"
    ).read_text(encoding="utf-8")
    index = "uq_approvals_pending_transcriber_store_relocate"
    assert index in migration and action.ACTION in migration and "context ->> 'old'" in migration
    assert ("approvals", index) in baseline.INDEX_MARKERS["20261221_135"]


@pytest.mark.asyncio
async def test_a_copy_is_recorded_on_the_request_it_names(monkeypatch):
    named = uuid.uuid4()
    request = types.SimpleNamespace(id=named)
    session = FakeAsyncSession(rows={(Approval, named): request})
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    record = AsyncMock(return_value=True)
    monkeypatch.setattr(proposal, "record_on_approval", record)
    await proposal.record_recopy(ok=True, body="Copied the store again", approval_id=str(named))
    assert record.await_args.args[0] is request


@pytest.mark.parametrize("approval_id", [None, "not-an-id", "00000000-0000-4000-8000-000000000001"])
@pytest.mark.asyncio
async def test_a_copy_that_names_no_known_request_is_recorded_on_none(monkeypatch, approval_id):
    """A copy from before names none, and the newest approved request must not be taken for it."""
    session = FakeAsyncSession(results=[FakeResult([("another-approved-request",)])])
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    entries = []

    async def _audit(operation, result="success", **details):
        entries.append((operation, result, details["details"]))
        return True

    monkeypatch.setattr(action, "audit_log", _audit)
    await proposal.record_recopy(ok=False, body="Copying the store again failed", approval_id=approval_id)
    ((operation, result, details),) = entries
    assert (operation, result) == (action.AuditAction.TRANSCRIBER_STORE_RELOCATE.value, "failed")
    assert details.pop("run_id")
    assert details == {"approval_id": None, "outcome": "Copying the store again failed"}
    assert session.statements == [] and session.added == []


@pytest.mark.asyncio
async def test_a_copy_that_nothing_could_record_is_reported_so_that_it_is_tried_again(monkeypatch):
    monkeypatch.setattr(proposal, "transcriber_data_dir", lambda: pathlib.Path("/new"))
    session = FakeAsyncSession(results=[FakeResult([])])
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    waited_for = []

    async def _audit(_operation, result="success", *, durable=False, **_details):
        waited_for.append(durable)
        return False

    monkeypatch.setattr(action, "audit_log", _audit)
    with pytest.raises(RuntimeError):
        await proposal.record_recopy(ok=True, body="Copied the store again")
    assert waited_for == [True]  # the only record: its row is awaited, not scheduled


@pytest.mark.asyncio
async def test_an_emptied_new_store_beside_the_one_in_use_is_put_to_the_owner(monkeypatch):
    created = []

    async def _none(*_args):
        return None

    async def _create(_db, old, new, kind, text):
        created.append((old, new, kind, text[0]))
        return "gate"

    pair = (pathlib.Path("/old"), pathlib.Path("/new"))
    monkeypatch.setattr(proposal, "pending_relocation", lambda: None)
    monkeypatch.setattr(proposal, "split_stores", lambda: None)
    monkeypatch.setattr(proposal, "emptied_beside_old", lambda: pair)
    monkeypatch.setattr(proposal, "_prior_proposal", _none)
    monkeypatch.setattr(proposal, "_create_proposal", _create)
    session = FakeAsyncSession()
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))

    assert await proposal.propose_store_relocation() == "gate"
    assert created == [(*pair, proposal.KIND_EMPTIED, "An emptied transcriber store lies beside the one in use")]


def _mark_copied(folder) -> None:
    (folder / proposal.STAGED_MARKER).write_text("{}", encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(("staged", "level"), [(True, "warning"), (False, "debug")])
async def test_a_copy_already_in_place_that_names_no_request_is_not_warned_about(monkeypatch, tmp_path, staged, level):
    _mark_copied(tmp_path)
    monkeypatch.setattr(proposal, "transcriber_data_dir", lambda: tmp_path)
    monkeypatch.setattr(proposal, "is_staged", lambda _new: staged)
    monkeypatch.setattr(proposal, "staged_approval_id", lambda _new: None)
    session = FakeAsyncSession()
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Scope(session))
    logger = MagicMock()
    monkeypatch.setattr(proposal, "logger", logger)
    await proposal.recover_run_record()
    assert [name for name, _args, _kwargs in logger.method_calls] == [level]
