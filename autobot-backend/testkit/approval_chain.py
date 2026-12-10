# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one approval-chain test fixture: isolate the approval machinery for a propose -> decide test (#22440).

Four test modules each carried their own ``chain(monkeypatch)`` fixture with the same first five lines: empty
the approval executor/proposer registries, silence the gate's notification, and swap the audit writer for a
recorder. They differed only in WHERE the audit writer is bound and WHAT is registered afterwards, so those two
things are the parameters (``ApprovalChain.capture_audit`` and the caller's own registration step).

Import it into a module as a fixture, then wrap it with a module fixture of a different name that registers the
action under test::

    from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture

    @pytest.fixture
    def my_chain(approval_chain):
        approval_chain.capture_audit("services.kb_cleanup_proposals.audit_log")
        register_my_action()
        return approval_chain
"""

from __future__ import annotations

from typing import Any

import pytest

from services import approval_execution
from services.approval_gate_service import ApprovalGateService


async def _no_notification() -> None:
    return None


class ApprovalChain:
    """Handle on an isolated approval machinery; ``audited`` is every recorded ``(operation, kwargs)``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch
        self.audited: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setattr(approval_execution, "_REGISTRY", {})
        monkeypatch.setattr(approval_execution, "_PROPOSERS", {})
        monkeypatch.setattr(ApprovalGateService, "_notify", lambda self, event, approval: _no_notification())
        self.capture_audit("services.approval_execution.audit_log")

    @property
    def operations(self) -> list[str]:
        return [operation for operation, _ in self.audited]

    def capture_audit(self, *targets: str) -> None:
        """Bind each dotted ``module.audit_log`` target to the recorder (an audit writer that always succeeds)."""

        async def _audit_log(operation: str, result: str = "success", **kwargs: Any) -> bool:
            self.audited.append((operation, {"result": result, **kwargs}))
            return True

        for target in targets:
            self._monkeypatch.setattr(target, _audit_log)


@pytest.fixture
def approval_chain(monkeypatch: pytest.MonkeyPatch) -> ApprovalChain:
    return ApprovalChain(monkeypatch)
