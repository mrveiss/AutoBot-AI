# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat session leases its OWN workspace, renews it, releases it, and never borrows another's (#23105)."""

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from llc.models.workspace_lease import LLCWorkspaceLease
from llc.services import workspace_lease as svc
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_result import FakeResult
from utils.workspaces_root import session_workspace_path

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
COMPANY = uuid.uuid4()
ROOT = Path("/ws-root")


def _lease(owner, path, **kw) -> LLCWorkspaceLease:
    base = {
        "id": uuid.uuid4(),
        "company_id": COMPANY,
        "path": path,
        "owner": owner,
        "purpose": svc.SESSION_PURPOSE,
        "acquired_at": NOW - timedelta(hours=1),
        "expires_at": NOW + timedelta(minutes=5),
        "released_at": None,
        "release_reason": None,
        "holders": [],
    }
    base.update(kw)
    return LLCWorkspaceLease(**base)


def test_the_session_directory_is_under_the_root_and_company_and_differs_per_session():
    one = session_workspace_path(ROOT, COMPANY, "chat:a")

    assert one == session_workspace_path(ROOT, COMPANY, "chat:a")
    assert one != session_workspace_path(ROOT, COMPANY, "chat:b")
    assert Path(one).is_relative_to(ROOT / str(COMPANY))
    assert ".." not in Path(one).parts


@pytest.mark.asyncio
async def test_a_session_takes_its_own_lease_on_its_own_directory(monkeypatch):
    path = session_workspace_path(ROOT, COMPANY, "chat:a")
    taken = _lease("chat:a", path)
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(return_value=None))
    acquire = AsyncMock(return_value=taken)
    monkeypatch.setattr(svc, "acquire_lease", acquire)

    got = await svc.acquire_session_workspace(
        object(), company_id=COMPANY, owner="chat:a", root=ROOT, holder="agent:s-1", now=NOW
    )

    assert got is taken
    kwargs = acquire.await_args.kwargs
    assert (kwargs["path"], kwargs["owner"], kwargs["company_id"]) == (path, "chat:a", COMPANY)
    assert kwargs["purpose"] == svc.SESSION_PURPOSE and "heartbeat_run_id" not in kwargs


@pytest.mark.asyncio
async def test_a_session_renews_the_lease_it_already_holds_instead_of_taking_another(monkeypatch):
    path = session_workspace_path(ROOT, COMPANY, "chat:a")
    mine = _lease("chat:a", path)
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(return_value=mine))
    acquire = AsyncMock()
    monkeypatch.setattr(svc, "acquire_lease", acquire)

    got = await svc.acquire_session_workspace(
        object(), company_id=COMPANY, owner="chat:a", root=ROOT, holder="agent:s-1", now=NOW
    )

    assert got is mine and mine.expires_at == NOW + timedelta(seconds=svc.LEASE_TTL_SECONDS)
    acquire.assert_not_awaited()


@pytest.mark.asyncio
async def test_another_holders_live_lease_is_never_borrowed(monkeypatch):
    path = session_workspace_path(ROOT, COMPANY, "chat:a")
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(return_value=_lease("run:other", path)))
    monkeypatch.setattr(svc, "acquire_lease", AsyncMock(side_effect=svc.WorkspaceLeaseHeld(path)))

    with pytest.raises(svc.WorkspaceLeaseHeld):
        await svc.acquire_session_workspace(
            object(), company_id=COMPANY, owner="chat:a", root=ROOT, holder="agent:s-1", now=NOW
        )


@pytest.mark.asyncio
async def test_the_lease_is_released_only_when_the_last_holder_on_any_worker_lets_go():
    mine = _lease("chat:a", "/ws-root/x", holders=["agent:s-1", "terminal:t-1", "overseer:s-1"])
    db = FakeAsyncSession(results=[FakeResult([mine])] * 3, default_result=FakeResult([]))

    assert (
        await svc.release_holder(db, "chat:a", "agent:s-1", svc.SESSION_RELEASE_REASON, now=NOW, company_id=COMPANY)
        == []
    )
    assert (
        await svc.release_holder(db, "chat:a", "overseer:s-1", svc.SESSION_RELEASE_REASON, now=NOW, company_id=COMPANY)
        == []
    )
    assert mine.released_at is None and mine.holders == ["terminal:t-1"]

    assert await svc.release_holder(
        db, "chat:a", "terminal:t-1", svc.SESSION_RELEASE_REASON, now=NOW, company_id=COMPANY
    ) == [mine]
    assert mine.released_at == NOW and mine.release_reason == svc.SESSION_RELEASE_REASON


@pytest.mark.asyncio
async def test_acquiring_records_the_holder_on_the_lease_under_the_row_lock(monkeypatch):
    path = session_workspace_path(ROOT, COMPANY, "chat:a")
    mine = _lease("chat:a", path, holders=["agent:s-1"])
    lookup = AsyncMock(return_value=mine)
    monkeypatch.setattr(svc, "lease_for_path", lookup)

    for _ in range(2):
        await svc.acquire_session_workspace(
            object(), company_id=COMPANY, owner="chat:a", root=ROOT, holder="terminal:t-1", now=NOW
        )

    assert mine.holders == ["agent:s-1", "terminal:t-1"], "recorded once, however often it renews"
    assert lookup.await_args.kwargs == {"lock": True}


# --- the chat pool and the run pool are independent ---------------------------------------------------------------


def _pool_count(runs, chats):
    """The count for each selector value: the run pool (False), the chat pool (True), and everything (None)."""

    async def count(_session, *, company_id, now=None, session_pool=None):
        return {False: runs, True: chats, None: runs + chats}[session_pool]

    return count


def _counts(monkeypatch, runs, chats):
    """Stand in for the live-lease count of each pool; the lease itself is added to a fake session."""
    monkeypatch.setattr(svc, "reclaim_expired", AsyncMock())
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(return_value=None))
    monkeypatch.setattr(svc, "live_lease_count", AsyncMock(side_effect=_pool_count(runs, chats)))
    return FakeAsyncSession(results=[], default_result=FakeResult([]))


@pytest.mark.asyncio
async def test_a_full_run_pool_does_not_block_a_chat_lease(monkeypatch):
    db = _counts(monkeypatch, runs=svc.WORKSPACE_CAP, chats=0)

    lease = await svc.acquire_lease(db, company_id=COMPANY, path="/ws/c", owner="chat:a", purpose="chat")

    assert lease.owner == "chat:a"


@pytest.mark.asyncio
async def test_a_full_chat_pool_does_not_block_a_run_lease(monkeypatch):
    db = _counts(monkeypatch, runs=0, chats=svc.CHAT_WORKSPACE_CAP)

    lease = await svc.acquire_lease(db, company_id=COMPANY, path="/ws/r", owner="agent-1", purpose="run")

    assert lease.owner == "agent-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("owner, full", [("chat:a", "chats"), ("user:alice", "chats"), ("agent-1", "runs")])
async def test_each_pool_refuses_at_its_own_ceiling(monkeypatch, owner, full):
    cap = svc.CHAT_WORKSPACE_CAP if full == "chats" else svc.WORKSPACE_CAP
    db = _counts(monkeypatch, runs=cap if full == "runs" else 0, chats=cap if full == "chats" else 0)

    with pytest.raises(svc.WorkspaceCapacityExhausted):
        await svc.acquire_lease(db, company_id=COMPANY, path="/ws/x", owner=owner, purpose="p")


def test_the_pool_a_lease_belongs_to_is_named_by_its_owner():
    assert svc.is_session_owner("chat:abc") and svc.is_session_owner("user:alice")
    assert not svc.is_session_owner("agent-1") and not svc.is_session_owner("session-a")


# --- a heartbeat renews a hold; it never takes a lease or records a holder that was released elsewhere ---------------


def _renew(db, holder="agent:s-1", owner="chat:a"):
    return svc.acquire_session_workspace(
        db, company_id=COMPANY, owner=owner, root=ROOT, holder=holder, now=NOW, renew_only=True
    )


def _path():
    return session_workspace_path(ROOT, COMPANY, "chat:a")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rows, why",
    [
        ([], "no unreleased lease on the path: released or reclaimed"),
        ([("chat:b", ["agent:s-1"], None, 5)], "another owner holds the path"),
        ([("chat:a", ["agent:s-1"], NOW - timedelta(minutes=1), 5)], "a released lease"),
        ([("chat:a", ["terminal:t-1"], None, 5)], "live, but this holder is no longer on it"),
    ],
)
async def test_a_renewal_of_a_hold_closed_elsewhere_raises_and_takes_or_creates_nothing(rows, why, monkeypatch):
    leases = [
        _lease(o, _path(), holders=h, released_at=r, expires_at=NOW + timedelta(minutes=m)) for o, h, r, m in rows
    ]
    db = FakeAsyncSession(results=[FakeResult(leases)])
    acquire = AsyncMock()
    monkeypatch.setattr(svc, "acquire_lease", acquire)

    with pytest.raises(svc.WorkspaceHolderReleased):
        await _renew(db)

    acquire.assert_not_awaited()
    assert db.added == [], why
    assert all(lease.holders == h for lease, (_, h, _, _) in zip(leases, rows)), "no holder is re-recorded"


@pytest.mark.asyncio
async def test_a_renewal_of_a_live_hold_moves_only_the_expiry(monkeypatch):
    mine = _lease("chat:a", _path(), holders=["agent:s-1", "terminal:t-1"])
    db = FakeAsyncSession(results=[FakeResult([mine])])
    acquire = AsyncMock()
    monkeypatch.setattr(svc, "acquire_lease", acquire)

    assert await _renew(db) is mine

    assert mine.expires_at == NOW + timedelta(seconds=svc.LEASE_TTL_SECONDS)
    assert mine.holders == ["agent:s-1", "terminal:t-1"] and mine.released_at is None
    acquire.assert_not_awaited()
    assert db.added == []


@pytest.mark.asyncio
async def test_a_lease_that_merely_expired_unreclaimed_is_renewed_in_place_not_read_as_a_close(monkeypatch):
    expired = _lease("chat:a", _path(), holders=["agent:s-1"], expires_at=NOW - timedelta(minutes=1))
    db = FakeAsyncSession(results=[FakeResult([expired])])
    acquire = AsyncMock()
    monkeypatch.setattr(svc, "acquire_lease", acquire)
    monkeypatch.setattr(svc, "live_lease_count", AsyncMock(return_value=0))

    assert await _renew(db) is expired

    assert expired.expires_at == NOW + timedelta(seconds=svc.LEASE_TTL_SECONDS) and expired.released_at is None
    assert expired.holders == ["agent:s-1"]
    acquire.assert_not_awaited()
    assert db.added == []


@pytest.mark.asyncio
@pytest.mark.parametrize("live, renews", [(svc.CHAT_WORKSPACE_CAP - 1, True), (svc.CHAT_WORKSPACE_CAP, False)])
async def test_an_expired_renewal_goes_through_pool_admission_and_is_refused_at_the_cap(live, renews, monkeypatch):
    expired = _lease("chat:a", _path(), holders=["agent:s-1"], expires_at=NOW - timedelta(minutes=1))
    db = FakeAsyncSession(results=[FakeResult([expired])])
    lock = AsyncMock()
    monkeypatch.setattr(svc, "_serialise_pool_admission", lock)
    monkeypatch.setattr(svc, "live_lease_count", AsyncMock(return_value=live))

    if renews:
        assert await _renew(db) is expired
        assert expired.expires_at == NOW + timedelta(seconds=svc.LEASE_TTL_SECONDS)
    else:
        with pytest.raises(svc.WorkspaceCapacityExhausted):
            await _renew(db)
        assert expired.expires_at < NOW, "a refused renewal leaves the lease expired"
    lock.assert_awaited_once_with(db, True)


@pytest.mark.asyncio
async def test_a_first_acquisition_is_serialised_per_path_before_the_lookup(monkeypatch):
    order = []
    monkeypatch.setattr(svc, "lock_workspace_path", AsyncMock(side_effect=lambda *a: order.append("lock")))
    live = _lease("chat:a", _path(), holders=["agent:s-1"], expires_at=NOW + timedelta(minutes=5))
    db = FakeAsyncSession(results=[FakeResult([live])])
    db_execute = db.execute

    async def traced(*args, **kwargs):
        order.append("lookup")
        return await db_execute(*args, **kwargs)

    db.execute = traced
    await _renew(db)

    assert order[:2] == ["lock", "lookup"]


@pytest.mark.asyncio
async def test_a_live_renewal_takes_no_pool_lock_and_no_count(monkeypatch):
    live = _lease("chat:a", _path(), holders=["agent:s-1"], expires_at=NOW + timedelta(minutes=5))
    db = FakeAsyncSession(results=[FakeResult([live])])
    lock, count = AsyncMock(), AsyncMock()
    monkeypatch.setattr(svc, "_serialise_pool_admission", lock)
    monkeypatch.setattr(svc, "live_lease_count", count)

    assert await _renew(db) is live
    lock.assert_not_awaited()
    count.assert_not_awaited()


@pytest.mark.asyncio
async def test_releasing_for_one_company_never_touches_the_same_owners_lease_in_another():
    """One owner (``user:<id>``) holds a lease per company (#23133): the release names the company it is for."""
    other = uuid.uuid4()
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(scalars=lambda: MagicMock(all=lambda: [])))

    await svc.release_holder(db, "user:u", "h-1", svc.SESSION_RELEASE_REASON, now=NOW, company_id=other)
    scoped = db.execute.await_args.args[0].compile()

    assert "company_id" in str(scoped.params.keys()) and other in scoped.params.values()
    assert COMPANY not in scoped.params.values()
    assert "llc_workspace_leases.company_id =" in str(scoped)
    with pytest.raises(TypeError, match="company_id"):
        await svc.release_holder(db, "user:u", "h-1", svc.SESSION_RELEASE_REASON, now=NOW)


@pytest.mark.asyncio
async def test_the_live_lease_count_filters_each_pool_in_sql():
    """The real predicate, not a stand-in: a regression that drops the owner filter shows in the compiled SQL."""
    from sqlalchemy.dialects import postgresql

    statements = []

    async def execute(statement):
        statements.append(str(statement.compile(dialect=postgresql.dialect())))
        return MagicMock(scalar_one=MagicMock(return_value=0))

    db = MagicMock(execute=execute)
    for pool in (True, False, None):
        await svc.live_lease_count(db, now=NOW, session_pool=pool, company_id=None)

    chats, runs, everything = statements
    assert "owner LIKE" in chats and "NOT" not in chats
    assert "owner LIKE" in runs and "NOT" in runs
    assert "owner LIKE" not in everything


@pytest.mark.asyncio
@pytest.mark.parametrize(("dialect", "locked"), [("postgresql", True), ("sqlite", False)])
async def test_the_path_lock_is_taken_on_postgresql_only(dialect, locked) -> None:
    session = MagicMock()
    session.get_bind.return_value.dialect.name = dialect
    session.execute = AsyncMock()

    await svc.lock_workspace_path(session, "/ws/company-a/conv-1")

    assert session.execute.await_count == (1 if locked else 0)
