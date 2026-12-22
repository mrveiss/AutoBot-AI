# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Code-source removal outbox: retry, stuck and proposal behaviour (#22642)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.models.code_source_removal import LLCCodeSourceRemoval as Entry
from llc.services import code_source_removal as svc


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
        counts = await svc.drain_removals(session)
    cleaned.assert_awaited_once()
    session.delete.assert_awaited_once_with(entry)
    assert counts == {"removed": 1, "failed": 0, "stuck": 0}


@pytest.mark.asyncio
async def test_failed_removal_is_kept_with_its_error_and_retried_then_succeeds():
    entry = _entry()
    first, second = _session([entry]), _session([entry])
    get, cleanup = _store(SimpleNamespace(shared_with=[]), SimpleNamespace(shared_with=[]))
    with get, cleanup:  # cleanup "ran" but the source record is still there (CLEANUP_FAILED)
        counts = await svc.drain_removals(first)
    first.delete.assert_not_awaited()
    assert counts["failed"] == 1 and entry.attempts == 1 and "still present" in entry.last_error
    get, cleanup = _store(SimpleNamespace(shared_with=[]), None)
    with get, cleanup:
        counts = await svc.drain_removals(second)
    second.delete.assert_awaited_once_with(entry)
    assert counts["removed"] == 1 and entry.attempts == 2


@pytest.mark.asyncio
async def test_a_raising_removal_is_recorded_not_propagated():
    entry = _entry()
    session = _session([entry])
    get, cleanup = _store(SimpleNamespace(shared_with=[]), cleanup=AsyncMock(side_effect=RuntimeError("clone busy")))
    with get, cleanup:
        counts = await svc.drain_removals(session)
    assert counts["failed"] == 1 and entry.last_error.startswith("RuntimeError")
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_entry_past_the_attempt_limit_is_marked_stuck_and_kept():
    entry = _entry(attempts=svc.LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS - 1)
    session = _session([entry], stuck=1)
    get, cleanup = _store(SimpleNamespace(shared_with=[]), SimpleNamespace(shared_with=[]))
    with get, cleanup:
        counts = await svc.drain_removals(session)
    assert entry.stuck_at is not None
    session.delete.assert_not_awaited()
    assert counts["stuck"] == 1


@pytest.mark.asyncio
async def test_a_shared_source_is_unlinked_only_and_the_entry_clears():
    entry = _entry()
    session = _session([entry])
    get, cleanup = _store(SimpleNamespace(shared_with=["other"]))
    with get, cleanup as cleaned:
        await svc.drain_removals(session)
    cleaned.assert_not_awaited()
    session.delete.assert_awaited_once_with(entry)


@pytest.mark.asyncio
async def test_stuck_entries_are_proposed_once_and_deleted_never():
    stuck = _entry(attempts=10)
    stuck.last_error = "boom"
    none_pending, listing = MagicMock(), MagicMock()
    none_pending.first.return_value = None
    listing.scalars.return_value.all.return_value = [stuck]
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[none_pending, listing])
    with patch.object(svc, "ApprovalService") as approval:
        approval.return_value.request_approval = AsyncMock(return_value="approval")
        assert await svc.propose_stuck(session) == "approval"
    kwargs = approval.return_value.request_approval.await_args.kwargs
    assert kwargs["payload"]["kind"] == svc.PROPOSAL_KIND and kwargs["payload"]["count"] == 1
    session.delete.assert_not_called()

    pending = MagicMock()
    pending.first.return_value = (uuid.uuid4(),)
    session.execute = AsyncMock(return_value=pending)
    with patch.object(svc, "ApprovalService") as approval:
        assert await svc.propose_stuck(session) is None
        approval.return_value.request_approval.assert_not_called()
