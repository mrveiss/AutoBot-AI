# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18395, #17038: the SLM's read of a rewrite approval returns status, action and slm_ids, and nothing else."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import internal_slm_legacy_email_approvals as route

_ID = uuid.uuid4()


def _session(approval: object) -> SimpleNamespace:
    return SimpleNamespace(get=AsyncMock(return_value=approval))


@pytest.mark.asyncio
async def test_returns_only_status_action_and_slm_ids() -> None:
    approval = SimpleNamespace(
        status="approved",
        decided_by_user="alice",
        context={"action": "user_email_normalize_rewrite", "slm_ids": ["u1"], "user_ids": ["u2"], "digest": "d"},
    )
    answer = await route.read_legacy_email_approval(_ID, _session(approval))
    assert answer.model_dump() == {"status": "approved", "action": "user_email_normalize_rewrite", "slm_ids": ["u1"]}


@pytest.mark.asyncio
async def test_an_unknown_approval_is_404() -> None:
    with pytest.raises(HTTPException) as missing:
        await route.read_legacy_email_approval(_ID, _session(None))
    assert missing.value.status_code == 404
