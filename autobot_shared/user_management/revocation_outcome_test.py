# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How ``commit_reporting_revocation`` reads a ``PostCommitCallbackError`` (#20443)."""

import pytest
from fastapi import HTTPException

from autobot_shared import db_session
from autobot_shared.membership_epoch import MembershipEpochBumpError
from autobot_shared.user_management import revocation_outcome as outcome
from autobot_shared.user_management.password_epoch import PasswordEpochWriteError


def _failing(monkeypatch, *errors):
    async def commit(_session):
        raise db_session.PostCommitCallbackError(list(errors))

    monkeypatch.setattr(outcome, "commit_and_run_post_commit", commit)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("errors", "expected"),
    [
        ([PasswordEpochWriteError("x"), ValueError("other")], outcome.REVOCATION_INCOMPLETE_MESSAGE),
        ([MembershipEpochBumpError("x"), ValueError("other")], outcome.MEMBERSHIP_INCOMPLETE_MESSAGE),
        ([MembershipEpochBumpError("x"), PasswordEpochWriteError("y")], outcome.REVOCATION_INCOMPLETE_MESSAGE),
    ],
)
async def test_a_mixed_error_list_with_a_marker_or_bump_error_answers_503(monkeypatch, errors, expected):
    _failing(monkeypatch, *errors)
    with pytest.raises(HTTPException) as caught:
        await outcome.commit_or_503(object())

    assert caught.value.status_code == 503 and caught.value.detail == expected


@pytest.mark.asyncio
async def test_only_unrelated_errors_propagate_unchanged(monkeypatch):
    _failing(monkeypatch, ValueError("other"))
    with pytest.raises(db_session.PostCommitCallbackError):
        await outcome.commit_or_503(object())


@pytest.mark.asyncio
async def test_the_membership_message_is_chosen_per_route(monkeypatch):
    _failing(monkeypatch, MembershipEpochBumpError("x"))
    with pytest.raises(HTTPException) as caught:
        await outcome.commit_or_503(object(), membership_message=outcome.MEMBERSHIP_HARD_DELETE_INCOMPLETE_MESSAGE)

    assert caught.value.detail == outcome.MEMBERSHIP_HARD_DELETE_INCOMPLETE_MESSAGE
