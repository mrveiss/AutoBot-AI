# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23199 option B: approving a remote-copy removal records the possible copy on the approval and deletes nothing."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.slm_credential_actions import SLM_SECRET_REMOTE_COPY_REMOVE, batch_id
from models.approval import ApprovalComment
from services import approval_execution
from services import slm_remote_copy_action as action

_KEYS = ["hf_token", "api_pepper"]
_APPROVAL_ID = uuid.UUID("00000000-0000-4000-8000-000000023199")


def test_the_action_is_registered_for_approve() -> None:
    action.register_remote_copy_remove_action()
    assert approval_execution.is_registered_action(SLM_SECRET_REMOTE_COPY_REMOVE.name)


@pytest.mark.asyncio
async def test_approving_records_the_possible_copies_on_the_approval_and_deletes_nothing() -> None:
    context = {"action": SLM_SECRET_REMOTE_COPY_REMOVE.name, "node_id": batch_id(_KEYS), "keys": _KEYS}
    session = SimpleNamespace(add=MagicMock(), commit=AsyncMock(), delete=AsyncMock(), execute=AsyncMock())

    await action.execute_remote_copy_remove(SimpleNamespace(id=_APPROVAL_ID, context=context), session)

    (comment,), _ = session.add.call_args
    assert isinstance(comment, ApprovalComment) and comment.approval_id == _APPROVAL_ID
    assert "api_pepper, hf_token" in comment.body and "deleted nothing" in comment.body
    session.commit.assert_awaited_once()
    session.delete.assert_not_awaited()
    session.execute.assert_not_awaited()
