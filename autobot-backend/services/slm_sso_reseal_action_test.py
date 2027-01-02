# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's SSO config re-seal is one more action on the SLM credential queue (#20744, #17038)."""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.schemas_slm_credential_proposals import CredentialClaim, CredentialProposal
from autobot_shared.slm_credential_actions import (
    ACTIONS,
    SLM_SECRET_MIGRATE,
    SLM_SSO_CONFIG_RESEAL,
    is_sso_reseal_subject,
    sso_reseal_subject,
)
from models.approval import ApprovalStatus
from services import approval_execution
from services import slm_sso_reseal_action as action
from services.slm_credential_claim import ClaimRefused, claim_approval
from services.slm_credential_texts import proposal_text

SUBJECT = sso_reseal_subject("0123456789abcdef")


def test_it_is_a_registered_action_the_queue_accepts():
    action.register_sso_config_reseal_action()
    assert approval_execution.is_registered_action(SLM_SSO_CONFIG_RESEAL.name)
    assert ACTIONS[SLM_SSO_CONFIG_RESEAL.name] is SLM_SSO_CONFIG_RESEAL
    body = {"action": SLM_SSO_CONFIG_RESEAL.name, "node_id": SUBJECT}
    assert CredentialProposal(**body).keys is None and CredentialClaim(**body).keys is None


def test_the_subject_names_the_key_so_a_later_rotation_needs_a_new_approval():
    assert is_sso_reseal_subject(SUBJECT) and SUBJECT != sso_reseal_subject("fedcba9876543210")
    assert not is_sso_reseal_subject("sso-providers") and not is_sso_reseal_subject("node-a")


@pytest.mark.asyncio
async def test_approving_records_a_comment_and_changes_nothing_else():
    session = SimpleNamespace(add=MagicMock(), commit=AsyncMock())
    approval = SimpleNamespace(id=uuid.uuid4())
    await action.execute_sso_config_reseal(approval, session)
    session.add.assert_called_once()
    comment = session.add.call_args.args[0]
    assert comment.approval_id == approval.id and "when an SLM admin runs" in comment.body
    session.commit.assert_awaited_once()


def test_the_approver_is_told_what_approving_does():
    title, description = proposal_text(SLM_SSO_CONFIG_RESEAL, SUBJECT)
    assert "SSO" in title and "nothing changes when you approve" in description
    assert "After a rotation" in description and "not these config fields" in description


@pytest.mark.asyncio
async def test_an_approval_for_another_action_cannot_be_claimed_for_it():
    approval = SimpleNamespace(
        company_id=None,
        status=ApprovalStatus.APPROVED.value,
        context={
            "action": SLM_SECRET_MIGRATE.name,
            "node_id": SUBJECT,
            "credential_kind": SLM_SECRET_MIGRATE.credential_kind,
        },
        decided_by_user="admin",
        decided_at=datetime.now(timezone.utc),
    )
    session = SimpleNamespace(get=AsyncMock(return_value=approval))
    with pytest.raises(ClaimRefused, match="another action"):
        await claim_approval(session, uuid.uuid4(), SLM_SSO_CONFIG_RESEAL, SUBJECT)
