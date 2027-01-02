# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A lost race on a one-pending index returns the winner's proposal, not a 500 (per node #20046, per key set #22655)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from api import internal_slm_credential_proposals as route
from api.schemas_slm_credential_proposals import CredentialProposal
from autobot_shared.slm_credential_actions import (
    SLM_SECRET_MIGRATE,
    SLM_SECRET_REMOTE_COPY_REMOVE,
    SSH_PASSWORD_DELETE,
    batch_id,
)
from testkit.fake_async_session import FakeAsyncSession

_KEYS = ["smtp_password", "ldap_bind"]  # pragma: allowlist secret -- key names
_FOR_A_NODE = CredentialProposal(action=SSH_PASSWORD_DELETE.name, node_id="node-1")
_FOR_A_KEY_SET = CredentialProposal(action=SLM_SECRET_MIGRATE.name, node_id=batch_id(_KEYS), keys=_KEYS)
_FOR_REMOTE_COPIES = CredentialProposal(action=SLM_SECRET_REMOTE_COPY_REMOVE.name, node_id=batch_id(_KEYS), keys=_KEYS)


async def _propose(list_approvals, create, body=_FOR_A_NODE):
    gate = MagicMock()
    gate.return_value.list_approvals = list_approvals
    gate.return_value.create_approval = create
    db = FakeAsyncSession()
    with patch.object(route, "ApprovalGateService", gate):
        # service_opt_in wraps the handler; the undecorated coroutine is what the route runs.
        handler = getattr(route.propose_credential_change, "__wrapped__", route.propose_credential_change)
        return await handler(body, db), db


@pytest.mark.parametrize("body, reads", [(_FOR_A_NODE, 1), (_FOR_A_KEY_SET, 2), (_FOR_REMOTE_COPIES, 1)])
async def test_a_lost_insert_race_returns_the_winning_proposal(body, reads) -> None:
    """*reads*: the states looked up before the insert; a migration also reuses an approved proposal."""
    winner = SimpleNamespace(id="w1", status="pending")
    lost = AsyncMock(side_effect=IntegrityError("insert", {}, Exception("unique")))
    reply, db = await _propose(AsyncMock(side_effect=[[]] * reads + [[winner]]), lost, body)
    assert (reply.approval_id, reply.created) == ("w1", False)
    assert db.rollbacks == 1


async def test_a_conflict_with_no_winner_is_not_swallowed() -> None:
    lost = AsyncMock(side_effect=IntegrityError("insert", {}, Exception("other")))
    with pytest.raises(IntegrityError):
        await _propose(AsyncMock(side_effect=[[], []]), lost)


async def test_contrast_no_conflict_creates() -> None:
    created = AsyncMock(return_value=SimpleNamespace(id="n1", status="pending"))
    reply, _ = await _propose(AsyncMock(return_value=[]), created)
    assert (reply.approval_id, reply.created) == ("n1", True)
