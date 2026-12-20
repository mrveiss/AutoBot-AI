# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup proposer raises one approval for an old store and never twice (#23526, #17038)."""

import pathlib
import types

import pytest

from services import approval_execution
from services import transcriber_store_relocation_action as action
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_result import FakeResult
from transcriber import store_relocation_proposal as proposal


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
    session = FakeAsyncSession(results=[FakeResult(["gate-1"])])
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


class _Scope:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *_exc):
        return False
