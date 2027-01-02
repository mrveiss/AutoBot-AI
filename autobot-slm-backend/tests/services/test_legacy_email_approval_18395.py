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

ApprovalRefused = approval.ApprovalRefused
#: Where the shared claim function reads its POST helper from.
_CLIENT_GLOBALS = approval.claim_at_queue.__globals__

_ID = str(uuid.uuid4())
_USER_A, _USER_B = uuid.uuid4(), uuid.uuid4()


def _answer(status_code: int = 200, **data: object) -> SimpleNamespace:
    body = {"status": "approved", "action": REWRITE_ACTION, "slm_ids": [str(_USER_A), str(_USER_B)], **data}
    return SimpleNamespace(status_code=status_code, json=lambda: body)


def _session(prior: list | None = None) -> MagicMock:
    result = MagicMock()
    result.all.return_value = [(extra,) for extra in (prior or [])]
    return SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock())


async def _verify(
    answer: object, prior: list | None = None, ids: tuple = (_USER_A,), claim: object | None = None
) -> AsyncMock:
    """Run verify_approval with the backend's GET answer, then its claim answer (200 unless *claim* says otherwise).

    The claim runs the real shared ``claim_at_queue``; only its POST is stood in for. Returns that POST.
    """
    post = AsyncMock(side_effect=[claim if claim is not None else _answer()])
    with (
        patch.object(approval, "call_main_backend", AsyncMock(side_effect=[answer])),
        patch.object(approval, "assert_egress_policy", AsyncMock()),
        patch.object(approval, "backend_url", return_value="https://backend.invalid"),
        patch.dict(_CLIENT_GLOBALS, {"post_to_queue": post}),
    ):
        await approval.verify_approval(_session(prior), _ID, list(ids))
    return post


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


def _refusal(detail: object) -> SimpleNamespace:
    return SimpleNamespace(status_code=409, json=lambda: {"detail": detail})


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["approval is not approved", "approval names another action"])
async def test_a_409_reason_from_the_backend_is_carried(reason: str) -> None:
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(_answer(), claim=_refusal(reason))
    assert (refused.value.status_code, refused.value.reason) == (403, reason)


@pytest.mark.asyncio
async def test_an_unknown_409_detail_is_not_echoed() -> None:
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(_answer(), claim=_refusal("a@example.test"))
    assert refused.value.reason == "approval already used"


@pytest.mark.asyncio
async def test_a_second_claim_409_refuses_403() -> None:
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(_answer(), claim=_answer(409))
    assert (refused.value.status_code, refused.value.reason) == (403, "approval already used")


@pytest.mark.asyncio
async def test_the_approval_is_claimed_by_post_after_the_checks_pass() -> None:
    """#22653: through the shared ``claim_at_queue``, at this approval kind's own path."""
    post = await _verify(_answer())
    post.assert_awaited_once_with(f"/api/internal/slm/legacy-email-approvals/{_ID}/claim", {"action": REWRITE_ACTION})


@pytest.mark.asyncio
async def test_a_mismatch_is_refused_before_anything_is_claimed() -> None:
    claim = AsyncMock()
    with patch.object(approval, "claim_at_queue", claim), pytest.raises(approval.RewriteRefused):
        await _verify(_answer(status="pending"))
    claim.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", [_answer(500), _answer(403), ApprovalRefused(503, "not reached")])
async def test_an_unclaimable_approval_refuses_503(claim: object) -> None:
    with pytest.raises(approval.RewriteRefused) as refused:
        await _verify(_answer(), claim=claim)
    assert (refused.value.status_code, refused.value.reason) == (503, "the approval could not be claimed")
