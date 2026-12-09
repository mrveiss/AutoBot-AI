# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18395, #17038: the SLM writes only for an approval the backend confirms, once, and refuses when it cannot ask."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.user_management.legacy_email_scan import REWRITE_ACTION
from services import legacy_email_approval as approval

_ID = str(uuid.uuid4())
_USER_A, _USER_B = uuid.uuid4(), uuid.uuid4()


def _answer(status_code: int = 200, **data: object) -> SimpleNamespace:
    body = {"status": "approved", "action": REWRITE_ACTION, "slm_ids": [str(_USER_A), str(_USER_B)], **data}
    return SimpleNamespace(status_code=status_code, json=lambda: body)


def _session(prior: list | None = None) -> MagicMock:
    result = MagicMock()
    result.all.return_value = [(extra,) for extra in (prior or [])]
    return SimpleNamespace(execute=AsyncMock(return_value=result))


async def _verify(answer: object, prior: list | None = None, ids: tuple = (_USER_A,)) -> None:
    call = AsyncMock(side_effect=answer) if isinstance(answer, Exception) else AsyncMock(return_value=answer)
    with (
        patch.object(approval, "call_main_backend", call),
        patch.object(approval, "assert_egress_policy", AsyncMock()),
        patch.object(approval, "backend_url", return_value="https://backend.invalid"),
    ):
        await approval.verify_approval(_session(prior), _ID, list(ids))


@pytest.mark.asyncio
async def test_a_verified_approval_passes() -> None:
    await _verify(_answer())


@pytest.mark.asyncio
async def test_an_unknown_approval_is_refused_403() -> None:
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(_answer(404))
    assert refused.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [{"action": "something_else"}, {"status": "pending"}, {"status": "rejected"}])
async def test_a_wrong_action_or_status_is_refused_403(override: dict) -> None:
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(_answer(**override))
    assert refused.value.status_code == 403


@pytest.mark.asyncio
async def test_ids_outside_the_approval_are_refused_403() -> None:
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(_answer(slm_ids=[str(_USER_A)]), ids=(_USER_A, _USER_B))
    assert refused.value.status_code == 403


@pytest.mark.asyncio
async def test_a_replayed_approval_is_refused_403() -> None:
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(_answer(), prior=[{"result": "attempted"}, {"result": "success"}])
    assert refused.value.status_code == 403


@pytest.mark.asyncio
async def test_a_failed_earlier_attempt_may_be_retried() -> None:
    await _verify(_answer(), prior=[{"result": "attempted"}, {"result": "failed"}])


@pytest.mark.asyncio
async def test_an_unreachable_backend_refuses() -> None:
    unreachable = approval.MainBackendUnavailable(503, "down", "connect")
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(unreachable)
    assert refused.value.status_code == 503
