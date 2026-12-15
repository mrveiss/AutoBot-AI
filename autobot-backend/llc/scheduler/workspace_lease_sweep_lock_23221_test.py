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


def _approval(paths):
    context = {"kind": "workspace_disposal", "workspaces": [{"path": p, "branch": "b"} for p in paths]}
    return SimpleNamespace(context=context, id=uuid.uuid4())


class _Session:
    def __init__(self, events):
        self.events = events

    async def commit(self):
        self.events.append(("commit", None))


def _wire(monkeypatch, approvals, events):
    async def _approved(_session):
        return approvals

    async def _lock(_session, path):
        events.append(("lock", path))

    async def _lease(_session, path):
        events.append(("check", path))

    async def _dispose(path, branch):
        events.append(("delete", path))
        return DisposalCheck(DisposalVerdict.LANDED, "on a remote")

    monkeypatch.setattr(sweep, "_approved_proposals", _approved)
    monkeypatch.setattr(sweep, "_serialise_path_acquisition", _lock)
    monkeypatch.setattr(sweep, "lease_for_path", _lease)
    monkeypatch.setattr(sweep, "dispose_workspace", _dispose)


@pytest.mark.asyncio
async def test_the_path_lock_is_taken_before_the_lease_check_and_held_across_the_delete(monkeypatch):
    events: list = []
    _wire(monkeypatch, [_approval(["/w/ok"])], events)

    assert await sweep._execute_approved(_Session(events)) == (1, 0)

    assert events == [("lock", "/w/ok"), ("check", "/w/ok"), ("delete", "/w/ok"), ("commit", None)]


@pytest.mark.asyncio
async def test_each_approval_is_its_own_transaction_and_locks_its_paths_in_sorted_order(monkeypatch):
    events: list = []
    _wire(monkeypatch, [_approval(["/w/b", "/w/a"]), _approval(["/w/c"])], events)

    await sweep._execute_approved(_Session(events))

    locks_and_commits = [event for event in events if event[0] in ("lock", "commit")]
    assert locks_and_commits == [
        ("lock", "/w/a"),
        ("lock", "/w/b"),
        ("commit", None),
        ("lock", "/w/c"),
        ("commit", None),
    ]


@pytest.mark.asyncio
async def test_every_lock_of_an_approval_precedes_its_first_delete(monkeypatch):
    events: list = []
    _wire(monkeypatch, [_approval(["/w/b", "/w/a"])], events)

    await sweep._execute_approved(_Session(events))

    kinds = [kind for kind, _ in events]
    assert kinds.index("delete") > max(i for i, kind in enumerate(kinds) if kind == "lock")
