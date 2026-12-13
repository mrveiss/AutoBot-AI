# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An approved command is never held twice by the verifier; a hold never has a blank reason (#21843)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.pre_action_verifier_guard import VerifierResult, VerifierVerdict
from autobot_shared.verifier_degradation import NO_RATIONALE_TEXT, VerifierDegradation, VerifierObservation
from chat_workflow.tool_dispatch_guards import enforce_pre_action_verifier
from services.ai_line_enforcement import shown_call_fingerprint

CALL = {"name": "execute_command", "params": {"command": "tool_parse <TOOL_CALL x>"}}


def _ctx(approved: bool) -> SimpleNamespace:
    fingerprints = frozenset({shown_call_fingerprint(CALL["name"], CALL["params"])}) if approved else frozenset()
    return SimpleNamespace(session_id="s1", context={}, approved_fingerprints=fingerprints)


def _blocked(rationale: str) -> VerifierResult:
    return VerifierResult(
        verdict=VerifierVerdict.BLOCK,
        refutation_probability=0.0,
        rationale=rationale,
        tool_name=CALL["name"],
        degradation=VerifierDegradation.UNPARSEABLE,
    )


async def _run(result: VerifierResult, ctx: SimpleNamespace):
    results: list = []
    with (
        patch("autobot_shared.pre_action_verifier_guard.PreActionVerifier.verify", AsyncMock(return_value=result)),
        patch("chat_workflow.tool_dispatch_guards.audit_verifier_degraded", AsyncMock()),
        patch("autobot_shared.pre_action_verifier_guard.HARD_BLOCK", False),
    ):
        message = await enforce_pre_action_verifier(dict(CALL, params=dict(CALL["params"])), ctx, results)
    return message, results


@pytest.mark.asyncio
async def test_approved_then_flagged_ends_the_step_refused_not_pending() -> None:
    message, results = await _run(_blocked("cannot read the call"), _ctx(approved=True))

    assert message.type == "error"
    assert message.metadata["verifier_refused_approved"] is True
    assert results[0]["status"] == "error"
    assert "pending_approval" not in {r["status"] for r in results}
    assert "cannot read the call" in message.content


@pytest.mark.asyncio
async def test_an_unapproved_flagged_call_is_still_held_for_approval() -> None:
    message, results = await _run(_blocked("cannot read the call"), _ctx(approved=False))

    assert message.type == "approval_required"
    assert results[0]["status"] == "pending_approval"


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_the_reason_after_the_colon_is_never_empty(approved: bool) -> None:
    message, _ = await _run(_blocked(""), _ctx(approved))

    assert NO_RATIONALE_TEXT in message.content
    assert not message.content.rstrip().endswith(":")


def test_an_empty_verifier_reply_carries_a_stated_reason() -> None:
    observation = VerifierObservation.from_reply("")

    assert observation.degradation is VerifierDegradation.UNPARSEABLE
    assert observation.rationale == NO_RATIONALE_TEXT
