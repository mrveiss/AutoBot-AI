# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Code-source removal outbox: retry, stuck and proposal behaviour (#22642)."""

import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.codebase_analytics import source_service, source_storage
from api.codebase_analytics.source_models import CodeSource, SourceStatus
from llc.models.code_source_removal import LLCCodeSourceRemoval as Entry
from llc.services import code_source_removal as svc
from llc.services import code_source_removal_action as action
from services.approval_execution import ActionRefused, is_registered_action, is_server_only_action


def _entry(attempts: int = 0) -> Entry:
    return Entry(
        id=uuid.uuid4(), project_id=uuid.uuid4(), company_id=uuid.uuid4(), code_source_id="src-1", attempts=attempts
    )


def _session(entries: list[Entry], stuck: int = 0) -> AsyncMock:
    result = MagicMock()
    result.scalars.return_value.all.return_value = entries
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    session.scalar = AsyncMock(return_value=stuck)
    session.delete = AsyncMock()
    return session


def _store(*gets, cleanup=None):
    return (
        patch("api.codebase_analytics.source_storage.get_source", AsyncMock(side_effect=list(gets))),
        patch(
            "api.codebase_analytics.source_service.delete_source_and_cleanup", cleanup or AsyncMock(return_value=True)
        ),
    )


@pytest.mark.asyncio
async def test_removal_succeeds_deletes_the_source_and_clears_the_entry():
    entry = _entry()
    session = _session([entry])
    get, cleanup = _store(SimpleNamespace(shared_with=[]), None)
    with get, cleanup as cleaned:
        counts = await svc.drain_source_removals(session)
    cleaned.assert_awaited_once()
    session.delete.assert_awaited_once_with(entry)
    assert counts == {"removed": 1, "failed": 0, "stuck": 0}


@pytest.mark.asyncio
async def test_failed_removal_is_kept_with_its_error_and_retried_then_succeeds():
    entry = _entry()
    first, second = _session([entry]), _session([entry])
    get, cleanup = _store(SimpleNamespace(shared_with=[]), SimpleNamespace(shared_with=[]))
    with get, cleanup:  # cleanup "ran" but the source record is still there (CLEANUP_FAILED)
        counts = await svc.drain_source_removals(first)
    first.delete.assert_not_awaited()
    assert counts["failed"] == 1 and entry.attempts == 1 and "still present" in entry.last_error
    get, cleanup = _store(SimpleNamespace(shared_with=[]), None)
    with get, cleanup:
        counts = await svc.drain_source_removals(second)
    second.delete.assert_awaited_once_with(entry)
    assert counts["removed"] == 1 and entry.attempts == 2


@pytest.mark.asyncio
async def test_a_source_that_survives_a_failed_index_purge_is_kept_for_retry(monkeypatch):
    """The real ``delete_source_and_cleanup``: the record stays, so the entry does too."""
    entry, source = _entry(), CodeSource(name="x")
    session = _session([entry])
    monkeypatch.setattr(source_storage, "get_source", AsyncMock(return_value=source))
    monkeypatch.setattr(source_service, "_purge_source_index", AsyncMock(return_value=False))
    monkeypatch.setattr(source_service, "save_source", AsyncMock(return_value=True))

    counts = await svc.drain_source_removals(session)

    session.delete.assert_not_awaited()
    assert counts["failed"] == 1 and entry.attempts == 1 and "still present" in entry.last_error
    assert source.status == SourceStatus.CLEANUP_FAILED


@pytest.mark.asyncio
async def test_a_raising_removal_is_recorded_not_propagated():
    entry = _entry()
    session = _session([entry])
    get, cleanup = _store(SimpleNamespace(shared_with=[]), cleanup=AsyncMock(side_effect=RuntimeError("clone busy")))
    with get, cleanup:
        counts = await svc.drain_source_removals(session)
    assert counts["failed"] == 1 and entry.last_error == "RuntimeError"  # no exception text reaches a reviewer
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_entry_past_the_attempt_limit_is_marked_stuck_and_kept():
    entry = _entry(attempts=svc.LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS - 1)
    session = _session([entry], stuck=1)
    get, cleanup = _store(SimpleNamespace(shared_with=[]), SimpleNamespace(shared_with=[]))
    with get, cleanup:
        counts = await svc.drain_source_removals(session)
    assert entry.stuck_at is not None
    session.delete.assert_not_awaited()
    assert counts["stuck"] == 1


@pytest.mark.asyncio
async def test_a_shared_source_is_unlinked_only_and_the_entry_clears():
    entry = _entry()
    session = _session([entry])
    get, cleanup = _store(SimpleNamespace(shared_with=["other"]))
    with get, cleanup as cleaned:
        await svc.drain_source_removals(session)
    cleaned.assert_not_awaited()
    session.delete.assert_awaited_once_with(entry)


def _rows(items: list) -> MagicMock:
    result = MagicMock()
    result.scalars.return_value.all.return_value = items
    return result


@pytest.mark.asyncio
async def test_each_company_is_proposed_only_its_own_stuck_entries_and_nothing_is_deleted():
    ours, theirs = _entry(attempts=10), _entry(attempts=10)
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_rows([ours, theirs]), _rows([]), _rows([])])
    session.begin_nested = MagicMock(return_value=nullcontext())
    with patch.object(svc, "ApprovalService") as approval:
        approval.return_value.request_approval = AsyncMock(side_effect=["a1", "a2"])
        assert await svc.propose_stuck(session) == ["a1", "a2"]
    for call, entry in zip(approval.return_value.request_approval.await_args_list, (ours, theirs)):
        payload = call.kwargs["payload"]
        assert call.kwargs["company_id"] == entry.company_id and payload["kind"] == svc.PROPOSAL_KIND
        assert [r["project_id"] for r in payload["removals"]] == [str(entry.project_id)]
    session.delete.assert_not_called()


@pytest.mark.asyncio
async def test_a_company_with_a_pending_proposal_is_not_proposed_again():
    entry = _entry(attempts=10)
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_rows([entry]), _rows([]), _rows([entry.company_id])])
    with patch.object(svc, "ApprovalService") as approval:
        assert await svc.propose_stuck(session) == []
        approval.return_value.request_approval.assert_not_called()


@pytest.mark.asyncio
async def test_a_rejected_proposal_stands_and_its_entry_is_not_proposed_again():
    refused, fresh = _entry(attempts=10), _entry(attempts=10)
    session = AsyncMock()
    rejected = _rows([{"removal_ids": [str(refused.id)]}])
    session.execute = AsyncMock(side_effect=[_rows([refused, fresh]), rejected, _rows([])])
    session.begin_nested = MagicMock(return_value=nullcontext())
    with patch.object(svc, "ApprovalService") as approval:
        approval.return_value.request_approval = AsyncMock(return_value="a1")
        assert await svc.propose_stuck(session) == ["a1"]
    payload = approval.return_value.request_approval.await_args.kwargs["payload"]
    assert payload["removal_ids"] == [str(fresh.id)] and payload["action"] == svc.ACTION


def _approval(requester: str, ids: list) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        company_id=uuid.uuid4(),
        status="approved",
        requested_by_agent=requester,
        decided_by_user="u",
        context={"action": svc.ACTION, "removal_ids": ids},
    )


@pytest.mark.asyncio
async def test_an_approved_proposal_requeues_only_its_listed_entries_of_its_own_company():
    entry_id = uuid.uuid4()
    approval = _approval(svc.PROPOSAL_REQUESTER, [str(entry_id)])
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(return_value=SimpleNamespace(rowcount=1))
    with patch.object(action, "audit_log", AsyncMock()):
        await action.execute_removal_retry(approval, session)
    statement = session.execute.await_args.args[0].compile()
    assert statement.params["company_id_1"] == approval.company_id and statement.params["id_1"] == [entry_id]
    assert statement.params["stuck_at"] is None and statement.params["attempts"] == 0
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_proposal_someone_else_filed_is_refused():
    session = AsyncMock()
    with pytest.raises(ActionRefused):
        await action.execute_removal_retry(_approval("a-user", [str(uuid.uuid4())]), session)
    session.execute.assert_not_awaited()


def test_the_retry_action_is_registered_server_only_and_the_board_route_runs_it():
    import llc.api.approvals  # noqa: F401,PLC0415 -- the route module registers the handler

    assert is_registered_action(svc.ACTION) and is_server_only_action(svc.ACTION)
