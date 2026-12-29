# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The fencing token of a workspace grant (#23221): a holder of an earlier grant is refused, whatever the owner."""

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from llc.models.workspace_lease import LLCWorkspaceLease
from llc.services import workspace_lease as svc
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_result import FakeResult
from utils.workspaces_root import session_workspace_path

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
COMPANY = uuid.uuid4()
ROOT = Path("/ws-root")
PATH = session_workspace_path(ROOT, COMPANY, "chat:a")


def _lease(owner="chat:a", generation=1, **kw) -> LLCWorkspaceLease:
    base = {
        "id": uuid.uuid4(),
        "company_id": COMPANY,
        "path": PATH,
        "owner": owner,
        "purpose": svc.SESSION_PURPOSE,
        "acquired_at": NOW - timedelta(hours=1),
        "expires_at": NOW + timedelta(minutes=5),
        "released_at": None,
        "release_reason": None,
        "holders": ["agent:s-1"],
        "generation": generation,
    }
    base.update(kw)
    return LLCWorkspaceLease(**base)


def _acquire(db, owner="chat:a"):
    return svc.acquire_lease(db, company_id=COMPANY, path=PATH, owner=owner, purpose="p", now=NOW)


async def _confirm(
    held, generation, owner="chat:a", holder="agent:s-1", renew_only=True, monkeypatch=None, highest=None
):
    """*highest*: the path's highest generation ever granted, released rows included (default: nothing newer)."""
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(return_value=held))
    newest = generation if highest is None else highest
    monkeypatch.setattr(svc, "_next_generation", AsyncMock(return_value=(newest or 0) + 1))
    return await svc.acquire_session_workspace(
        object(),
        company_id=COMPANY,
        owner=owner,
        root=ROOT,
        holder=holder,
        now=NOW,
        renew_only=renew_only,
        generation=generation,
    )


# --- the grant bumps the generation ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_new_grant_takes_the_paths_highest_generation_plus_one():
    # reclaim -> none; lease_for_path -> none; live count -> 0; highest generation on the path -> 7
    db = FakeAsyncSession(results=[FakeResult([]), FakeResult([]), FakeResult([0]), FakeResult([7])])

    lease = await _acquire(db)

    assert lease.generation == 8


@pytest.mark.asyncio
async def test_the_first_grant_on_a_path_is_generation_one():
    db = FakeAsyncSession(results=[FakeResult([]), FakeResult([]), FakeResult([0]), FakeResult([None])])

    assert (await _acquire(db)).generation == 1


@pytest.mark.asyncio
async def test_the_next_generation_counts_released_rows_of_the_path():
    """The highest is read over every row of the path, so a regrant after a release never reuses a token."""
    db = FakeAsyncSession(default_result=FakeResult([3]))

    await svc._next_generation(db, PATH)

    where = str(db.statements[-1].compile(compile_kwargs={"literal_binds": True}))
    assert "max(llc_workspace_leases.generation)" in where and "released_at" not in where


# --- AC2: a holder of an earlier grant is refused, whatever the owner ---------------------------------------


@pytest.mark.asyncio
async def test_a_holder_of_an_earlier_grant_of_the_same_owner_is_fenced(monkeypatch):
    regranted = _lease(generation=2)  # the same owner's lease was granted again while this holder stalled

    with pytest.raises(svc.WorkspaceFenced):
        await _confirm(regranted, generation=1, monkeypatch=monkeypatch)


@pytest.mark.asyncio
async def test_a_holder_of_an_earlier_grant_is_fenced_when_another_owner_holds_the_path_now(monkeypatch):
    """The literal cross-owner case: a run's lease on a shared path was granted to another owner since."""
    other_owner = _lease(owner="agent-b", generation=2, holders=[])

    with pytest.raises(svc.WorkspaceFenced):
        await _confirm(other_owner, generation=1, monkeypatch=monkeypatch)


@pytest.mark.asyncio
async def test_a_regrant_to_another_owner_through_acquire_lease_carries_the_next_generation():
    """Cross-owner at ``acquire_lease`` level: owner A's released grant is generation 1, owner B's is 2."""
    db = FakeAsyncSession(results=[FakeResult([]), FakeResult([]), FakeResult([0]), FakeResult([1])])

    granted = await _acquire(db, owner="agent-b")

    assert granted.owner == "agent-b" and granted.generation == 2
    assert granted.generation != 1, "the earlier owner's token no longer matches"


@pytest.mark.asyncio
async def test_fenced_is_a_released_holder_so_every_existing_handler_drops_the_hold():
    assert issubclass(svc.WorkspaceFenced, svc.WorkspaceHolderReleased)


# --- AC3: the same grant is unaffected -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_renewal_at_the_granted_generation_renews_in_place_and_keeps_it(monkeypatch):
    mine = _lease(generation=4)
    acquire = AsyncMock()
    monkeypatch.setattr(svc, "acquire_lease", acquire)

    got = await _confirm(mine, generation=4, monkeypatch=monkeypatch)

    assert got is mine and mine.generation == 4
    assert mine.expires_at == NOW + timedelta(seconds=svc.LEASE_TTL_SECONDS)
    acquire.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_expired_never_reclaimed_lease_is_revived_by_its_holder_at_the_same_generation(monkeypatch):
    expired = _lease(generation=4, expires_at=NOW - timedelta(hours=1))
    monkeypatch.setattr(svc, "_admit_to_pool", AsyncMock())

    got = await _confirm(expired, generation=4, monkeypatch=monkeypatch)

    assert got is expired and got.generation == 4 and got.is_live(NOW)


@pytest.mark.asyncio
async def test_a_holder_joining_a_live_lease_does_not_bump_it_or_need_a_generation(monkeypatch):
    live = _lease(generation=4, holders=["agent:s-1"])
    acquire = AsyncMock()
    monkeypatch.setattr(svc, "acquire_lease", acquire)

    got = await _confirm(live, generation=None, holder="shell:p-1", renew_only=False, monkeypatch=monkeypatch)

    assert got is live and got.generation == 4 and "shell:p-1" in got.holders
    acquire.assert_not_awaited()


@pytest.mark.asyncio
async def test_without_a_generation_a_renewal_is_not_fenced(monkeypatch):
    assert (await _confirm(_lease(generation=9), generation=None, monkeypatch=monkeypatch)).generation == 9


@pytest.mark.asyncio
async def test_a_lease_that_is_gone_is_released_not_fenced(monkeypatch):
    with pytest.raises(svc.WorkspaceHolderReleased) as raised:
        await _confirm(None, generation=1, monkeypatch=monkeypatch)
    assert not isinstance(raised.value, svc.WorkspaceFenced)


@pytest.mark.asyncio
async def test_a_holder_is_fenced_when_a_later_grant_on_its_path_has_since_ended(monkeypatch):
    """No lease is live now, but generation 2 was granted and released since: that is a reassignment, not a close."""
    with pytest.raises(svc.WorkspaceFenced):
        await _confirm(None, generation=1, highest=2, monkeypatch=monkeypatch)


# --- Q2: acquire_lease serialises on the path before its live check ------------------------------------------


@pytest.mark.asyncio
async def test_acquire_lease_takes_the_path_lock_before_reclaiming_or_looking_the_path_up(monkeypatch):
    order = []
    monkeypatch.setattr(svc, "lock_workspace_path", AsyncMock(side_effect=lambda *a: order.append("lock")))
    monkeypatch.setattr(svc, "reclaim_expired", AsyncMock(side_effect=lambda *a, **k: order.append("reclaim") or []))
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(side_effect=lambda *a, **k: order.append("check")))
    monkeypatch.setattr(svc, "_admit_to_pool", AsyncMock())
    monkeypatch.setattr(svc, "_next_generation", AsyncMock(return_value=1))

    session = FakeAsyncSession()
    await _acquire(session)

    assert order == ["lock", "reclaim", "check"]
    svc.lock_workspace_path.assert_awaited_once_with(session, PATH)  # the grant's own transaction, on its path
