# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The disposal check and the delete are one decision under the path lock, committed per approval (#23221)."""

import uuid
from types import SimpleNamespace

import pytest

from llc.scheduler import workspace_lease_sweep as sweep
from llc.services.workspace_disposal import DisposalCheck, DisposalVerdict
from testkit.fake_async_session import FakeAsyncSession


def _approval(paths):
    context = {"kind": "workspace_disposal", "workspaces": [{"path": p, "branch": "b"} for p in paths]}
    return SimpleNamespace(context=context, id=uuid.uuid4())


def _wire(monkeypatch, approvals, events, session):
    """Each event records how many commits the session had made when it happened."""

    async def _approved(_session):
        return approvals

    async def _lock(_session, path):
        events.append(("lock", path, session.commits))

    async def _lease(_session, path):
        events.append(("check", path, session.commits))

    async def _dispose(path, branch):
        events.append(("delete", path, session.commits))
        return DisposalCheck(DisposalVerdict.LANDED, "on a remote")

    monkeypatch.setattr(sweep, "_approved_proposals", _approved)
    monkeypatch.setattr(sweep, "lock_workspace_path", _lock)
    monkeypatch.setattr(sweep, "lease_for_path", _lease)
    monkeypatch.setattr(sweep, "dispose_workspace", _dispose)


@pytest.mark.asyncio
async def test_the_path_lock_is_taken_before_the_lease_check_and_held_across_the_delete(monkeypatch):
    events: list = []
    session = FakeAsyncSession()
    _wire(monkeypatch, [_approval(["/w/ok"])], events, session)

    assert await sweep._execute_approved(session) == (1, 0)

    # lock, check and delete all happen inside the one transaction, which commits only after the delete
    assert events == [("lock", "/w/ok", 0), ("check", "/w/ok", 0), ("delete", "/w/ok", 0)]
    assert session.commits == 1


@pytest.mark.asyncio
async def test_each_approval_is_its_own_transaction_and_locks_its_paths_in_sorted_order(monkeypatch):
    events: list = []
    session = FakeAsyncSession()
    _wire(monkeypatch, [_approval(["/w/b", "/w/a"]), _approval(["/w/c"])], events, session)

    await sweep._execute_approved(session)

    # the first approval's paths lock sorted before any commit; the second's lock after the first commit
    assert [(path, commits) for kind, path, commits in events if kind == "lock"] == [
        ("/w/a", 0),
        ("/w/b", 0),
        ("/w/c", 1),
    ]
    assert session.commits == 2


@pytest.mark.asyncio
async def test_every_lock_of_an_approval_precedes_its_first_delete(monkeypatch):
    events: list = []
    session = FakeAsyncSession()
    _wire(monkeypatch, [_approval(["/w/b", "/w/a"])], events, session)

    await sweep._execute_approved(session)

    kinds = [kind for kind, _path, _commits in events]
    assert kinds.index("delete") > max(i for i, kind in enumerate(kinds) if kind == "lock")
