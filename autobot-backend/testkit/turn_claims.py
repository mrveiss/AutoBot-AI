# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The claim a chat turn holds on its thread, in memory, so no test waits on a real Redis (#16805).

Every turn takes the claim before it runs (``chat_workflow.thread_slot``). Without this a test would reach whatever
Redis the machine has, and a claim left there would hold a later test for the whole wait limit.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

#: No test waits the production limit for a thread.
SLOT_WAIT_SECONDS = 5.0


class FakeTurnClaims(dict):
    """scope -> holder, answering as the work-claim registry does for exclusive claims."""

    async def try_acquire(self, scope, *, task_id, **_):
        from autobot_shared.coordination.work_claims import ClaimConflict

        if self.setdefault(scope, task_id) != task_id:
            return ClaimConflict(requested=scope, holder=None)
        return object()

    async def renew(self, scope, *, task_id, **_):
        return self.get(scope) == task_id

    async def release_scope(self, scope, *, task_id, **_):
        if self.get(scope) != task_id:
            return False
        del self[scope]
        return True

    async def list_claims(self, _kind=None):
        return [SimpleNamespace(scope=scope) for scope in self]


@pytest.fixture(autouse=True)
def fake_turn_claims(monkeypatch):
    """Bind ``thread_slot`` to a fresh registry; a no-op until a test module has imported the chat turn code."""
    claims = FakeTurnClaims()
    module = sys.modules.get("chat_workflow.thread_slot")
    if module is not None:
        for name in ("try_acquire", "renew", "release_scope", "list_claims"):
            monkeypatch.setattr(module, name, getattr(claims, name))
        monkeypatch.setattr(module, "SLOT_WAIT_SECONDS", SLOT_WAIT_SECONDS)
    return claims
