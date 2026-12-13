# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat session leases its OWN workspace, renews it, releases it, and never borrows another's (#23105)."""

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from llc.models.workspace_lease import LLCWorkspaceLease
from llc.services import workspace_lease as svc
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_result import FakeResult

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
    }
    base.update(kw)
    return LLCWorkspaceLease(**base)


def test_the_session_directory_is_under_the_root_and_company_and_differs_per_session():
    one = svc.session_workspace_path(ROOT, COMPANY, "chat:a")

    assert one == svc.session_workspace_path(ROOT, COMPANY, "chat:a")
    assert one != svc.session_workspace_path(ROOT, COMPANY, "chat:b")
    assert Path(one).is_relative_to(ROOT / str(COMPANY))
    assert ".." not in Path(one).parts


@pytest.mark.asyncio
async def test_a_session_takes_its_own_lease_on_its_own_directory(monkeypatch):
    path = svc.session_workspace_path(ROOT, COMPANY, "chat:a")
    taken = _lease("chat:a", path)
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(return_value=None))
    acquire = AsyncMock(return_value=taken)
    monkeypatch.setattr(svc, "acquire_lease", acquire)

    got = await svc.acquire_session_workspace(object(), company_id=COMPANY, owner="chat:a", root=ROOT, now=NOW)

    assert got is taken
    kwargs = acquire.await_args.kwargs
    assert (kwargs["path"], kwargs["owner"], kwargs["company_id"]) == (path, "chat:a", COMPANY)
    assert kwargs["purpose"] == svc.SESSION_PURPOSE and "heartbeat_run_id" not in kwargs


@pytest.mark.asyncio
async def test_a_session_renews_the_lease_it_already_holds_instead_of_taking_another(monkeypatch):
    path = svc.session_workspace_path(ROOT, COMPANY, "chat:a")
    mine = _lease("chat:a", path)
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(return_value=mine))
    acquire = AsyncMock()
    monkeypatch.setattr(svc, "acquire_lease", acquire)

    got = await svc.acquire_session_workspace(object(), company_id=COMPANY, owner="chat:a", root=ROOT, now=NOW)

    assert got is mine and mine.expires_at == NOW + timedelta(seconds=svc.LEASE_TTL_SECONDS)
    acquire.assert_not_awaited()


@pytest.mark.asyncio
async def test_another_holders_live_lease_is_never_borrowed(monkeypatch):
    path = svc.session_workspace_path(ROOT, COMPANY, "chat:a")
    monkeypatch.setattr(svc, "lease_for_path", AsyncMock(return_value=_lease("run:other", path)))
    monkeypatch.setattr(svc, "acquire_lease", AsyncMock(side_effect=svc.WorkspaceLeaseHeld(path)))

    with pytest.raises(svc.WorkspaceLeaseHeld):
        await svc.acquire_session_workspace(object(), company_id=COMPANY, owner="chat:a", root=ROOT, now=NOW)


@pytest.mark.asyncio
async def test_closing_the_session_releases_its_lease_with_the_session_reason():
    mine = _lease("chat:a", "/ws-root/x")
    db = FakeAsyncSession(results=[FakeResult([mine])], default_result=FakeResult([]))

    released = await svc.release_for_owner(db, "chat:a", svc.SESSION_RELEASE_REASON, now=NOW)

    assert released == [mine] and mine.released_at == NOW
    assert mine.release_reason == svc.SESSION_RELEASE_REASON
