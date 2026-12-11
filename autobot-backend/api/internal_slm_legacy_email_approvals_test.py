# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18395, #17038: the SLM's read of a rewrite approval returns status, action and slm_ids, and nothing else."""

import re
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from api import internal_slm_legacy_email_approvals as route
from autobot_shared.user_management.legacy_email_scan import REWRITE_ACTION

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


def _claim_session(rowcount: int, approval: object) -> SimpleNamespace:
    return SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(rowcount=rowcount)),
        get=AsyncMock(return_value=approval),
        commit=AsyncMock(),
        rollback=AsyncMock(),
    )


_APPROVED = SimpleNamespace(status="approved", context={"action": "user_email_normalize_rewrite", "slm_ids": ["u1"]})


@pytest.mark.asyncio
async def test_the_first_claim_commits_and_returns_the_fields() -> None:
    session = _claim_session(1, _APPROVED)
    answer = await route.claim_legacy_email_approval(_ID, session)
    assert answer.slm_ids == ["u1"]
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_second_claim_is_409() -> None:
    with pytest.raises(HTTPException) as spent:
        await route.claim_legacy_email_approval(_ID, _claim_session(0, _APPROVED))
    assert spent.value.status_code == 409


@pytest.mark.asyncio
async def test_concurrent_claims_spend_the_approval_once() -> None:
    """The atomic UPDATE's rowcount is the arbiter: of N racing claims exactly the one that sees 1 succeeds."""
    rowcounts = iter([1, 0, 0])
    outcomes = []
    for _ in range(3):
        try:
            await route.claim_legacy_email_approval(_ID, _claim_session(next(rowcounts), _APPROVED))
            outcomes.append(200)
        except HTTPException as refused:
            outcomes.append(refused.status_code)
    assert outcomes == [200, 409, 409]


def test_the_legacy_email_claim_statement_carries_all_three_guards() -> None:
    """The route's real UPDATE, compiled for Postgres, is guarded by status, action and an unset consumed_at."""
    compiled = route.legacy_email_claim_statement(_ID).compile(dialect=postgresql.dialect())
    sql, params = str(compiled), compiled.params
    where = sql.split(" WHERE ", 1)[1]
    assert "approvals.status = " in where
    assert where.count("approvals.context ->> ") == 2
    assert re.search(r"approvals\.context ->> \S+\) IS NULL", where)
    bound = list(params.values())  # a JSON path binds as a dict, so values are not hashable into a set
    assert all(want in bound for want in ("approved", "action", REWRITE_ACTION, "consumed_at"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("approval", "reason"),
    [
        (SimpleNamespace(status="pending", context={"action": REWRITE_ACTION}), "approval is not approved"),
        (SimpleNamespace(status="approved", context={"action": "other"}), "approval names another action"),
        (_APPROVED, "approval already used"),
    ],
)
async def test_a_refused_claim_says_why(approval: object, reason: str) -> None:
    with pytest.raises(HTTPException) as refused:
        await route.claim_legacy_email_approval(_ID, _claim_session(0, approval))
    assert (refused.value.status_code, refused.value.detail) == (409, reason)


@pytest.mark.asyncio
async def test_claiming_an_unknown_approval_is_404() -> None:
    with pytest.raises(HTTPException) as missing:
        await route.claim_legacy_email_approval(_ID, _claim_session(0, None))
    assert missing.value.status_code == 404
