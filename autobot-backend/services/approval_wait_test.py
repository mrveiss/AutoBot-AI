# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The wait on one approval row: a read that fails, the deadline and a cancelled wait (#13421)."""

import asyncio
import uuid
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.time_utils import now_utc
from services import approval_wait
from testkit.fake_async_session import FakeAsyncSession


@pytest.fixture
def service(monkeypatch):
    """The service the waiter reads and writes through."""
    fake = AsyncMock()
    monkeypatch.setattr(approval_wait, "ApprovalGateService", lambda db: fake)
    monkeypatch.setattr(approval_wait, "get_async_session_factory", lambda: lambda: FakeAsyncSession())
    return fake


def _in(seconds):
    return now_utc() + timedelta(seconds=seconds)


@pytest.mark.asyncio
async def test_a_failed_read_is_tried_again_and_the_decision_is_still_seen(service, monkeypatch):
    status = AsyncMock(side_effect=[OSError("database down"), "approved"])
    monkeypatch.setattr(approval_wait, "_status_of", status)

    assert await approval_wait.wait_for_decision(uuid.uuid4(), _in(30), 0.01) == "approved"
    assert status.await_count == 2


@pytest.mark.asyncio
async def test_reads_that_fail_until_the_deadline_are_not_a_yes(service, monkeypatch):
    monkeypatch.setattr(approval_wait, "_status_of", AsyncMock(side_effect=OSError("database down")))
    service.expire_if_pending.side_effect = OSError("database down")

    assert await approval_wait.wait_for_decision(uuid.uuid4(), _in(0.05), 0.01) == "pending"


async def _stall(*_args):
    await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_stalled_database_calls_end_the_wait_without_a_yes(service, monkeypatch):
    monkeypatch.setattr(approval_wait, "_MIN_CALL_SECONDS", 0.05)
    monkeypatch.setattr(approval_wait, "_status_of", _stall)
    service.expire_if_pending.side_effect = _stall
    waiter = approval_wait.wait_for_decision(uuid.uuid4(), _in(0.05), 0.01)

    assert await asyncio.wait_for(waiter, timeout=30) == "pending"


@pytest.mark.asyncio
async def test_the_deadline_expires_this_row_and_no_other(service, monkeypatch):
    monkeypatch.setattr(approval_wait, "_status_of", AsyncMock(side_effect=["pending", "expired"]))
    approval_id = uuid.uuid4()

    assert await approval_wait.wait_for_decision(approval_id, _in(-1), 0.01) == "expired"

    service.expire_if_pending.assert_awaited_once_with(approval_id)
    service.expire_stale.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cancelled_wait_withdraws_its_row(service, monkeypatch):
    status = AsyncMock(return_value="pending")
    monkeypatch.setattr(approval_wait, "_status_of", status)
    approval_id = uuid.uuid4()
    waiter = asyncio.create_task(approval_wait.wait_for_decision(approval_id, _in(30), 30))
    await eventually(lambda: status.await_count, watch=waiter)

    waiter.cancel()

    with pytest.raises(asyncio.CancelledError):
        await waiter
    service.withdraw.assert_awaited_once_with(approval_id)


@pytest.mark.asyncio
async def test_a_stalled_withdraw_does_not_hold_a_cancelled_wait(service, monkeypatch):
    monkeypatch.setattr(approval_wait, "_MIN_CALL_SECONDS", 0.05)
    status = AsyncMock(return_value="pending")
    monkeypatch.setattr(approval_wait, "_status_of", status)
    service.withdraw.side_effect = _stall
    waiter = asyncio.create_task(approval_wait.wait_for_decision(uuid.uuid4(), _in(30), 30))
    await eventually(lambda: status.await_count, watch=waiter)

    waiter.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(waiter, timeout=30)
    service.withdraw.assert_awaited_once()
