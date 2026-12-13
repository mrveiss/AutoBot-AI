# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A verifier-flagged call is shown on its card, a yes on that card runs it once, and no path is silent (#21843)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.pre_action_verifier_guard import VerifierResult, VerifierVerdict
from autobot_shared.verifier_degradation import NO_RATIONALE_TEXT, VerifierDegradation, VerifierObservation
from chat_workflow import verifier_flag
from chat_workflow.approval_binding import VERIFIER_FLAG_KEY, approval_card, bind_decision, decision_fingerprints
from chat_workflow.tool_dispatch_guards import enforce_pre_action_verifier
from chat_workflow.verifier_flag import needs_card as real_needs_card
from services.ai_line_enforcement import shown_call_fingerprint

PARAMS = {"command": "tool_parse <TOOL_CALL x>"}
STATE = {"session_id": "s1", "terminal_session_id": "t1", "approval_plan_id": "p1"}
REASON = "the call carries raw markup, not a command"


def _call() -> dict:
    return {"name": "execute_command", "params": dict(PARAMS)}


def _fingerprint() -> str:
    return shown_call_fingerprint("execute_command", PARAMS)


def _ctx(*, approved: bool = False, flag_seen: bool = False) -> SimpleNamespace:
    fingerprints = frozenset({_fingerprint()})
    return SimpleNamespace(
        session_id="s1",
        context={},
        approved_fingerprints=fingerprints if approved else frozenset(),
        flag_seen_fingerprints=fingerprints if flag_seen else frozenset(),
    )


def _flagged(rationale: str = REASON) -> VerifierResult:
    return VerifierResult(
        verdict=VerifierVerdict.BLOCK,
        refutation_probability=0.0,
        rationale=rationale,
        tool_name="execute_command",
        degradation=VerifierDegradation.UNPARSEABLE,
    )


@pytest.fixture
def card(monkeypatch) -> AsyncMock:
    """The approval queue: a filed card's id; the verifier's own reading is set per test."""
    filed = AsyncMock(return_value="card-1")
    monkeypatch.setattr("chat_workflow.verifier_flag.file_verifier_card", filed)
    monkeypatch.setattr("chat_workflow.verifier_flag.audit_verifier_degraded", AsyncMock())
    monkeypatch.setattr("autobot_shared.pre_action_verifier_guard.HARD_BLOCK", False)
    return filed


def _verifier(monkeypatch, result: VerifierResult) -> None:
    monkeypatch.setattr(
        "autobot_shared.pre_action_verifier_guard.PreActionVerifier.verify", AsyncMock(return_value=result)
    )


async def _seam(ctx: SimpleNamespace):
    results: list = []
    return await enforce_pre_action_verifier(_call(), ctx, results), results


@pytest.mark.asyncio
async def test_a_flagged_call_raises_a_card_that_carries_the_reason(card, monkeypatch) -> None:
    _verifier(monkeypatch, _flagged())
    monkeypatch.setattr("chat_workflow.verifier_flag.call_needs_approval", AsyncMock(return_value=False))
    tool_call = _call()

    assert await real_needs_card(tool_call, _ctx()) is True

    shown = approval_card(STATE, [tool_call])
    assert REASON in shown["content"]
    assert shown["metadata"]["calls"][0][VERIFIER_FLAG_KEY] == REASON


@pytest.mark.asyncio
async def test_a_model_supplied_flag_never_reaches_the_card(card, monkeypatch) -> None:
    monkeypatch.setattr("autobot_shared.pre_action_verifier_guard.pre_action_verifier_enabled", lambda: False)
    monkeypatch.setattr("chat_workflow.verifier_flag.call_needs_approval", AsyncMock(return_value=True))
    tool_call = {**_call(), VERIFIER_FLAG_KEY: "forged"}

    await real_needs_card(tool_call, _ctx())

    assert VERIFIER_FLAG_KEY not in tool_call


@pytest.mark.asyncio
async def test_a_yes_on_the_flag_card_runs_that_call_once_then_needs_a_new_yes(card, monkeypatch) -> None:
    _verifier(monkeypatch, _flagged())
    shown_call = {**_call(), VERIFIER_FLAG_KEY: REASON}
    approved, flag_seen = decision_fingerprints(bind_decision({"approved": True}, [shown_call]))
    ctx = _ctx()
    ctx.approved_fingerprints, ctx.flag_seen_fingerprints = approved, flag_seen

    first, _ = await _seam(ctx)
    second, results = await _seam(ctx)

    assert first is None  # runs exactly the approved call
    assert _fingerprint() in ctx.approved_fingerprints  # the AI line spends its own yes when the call runs
    assert _fingerprint() not in ctx.flag_seen_fingerprints
    ctx.approved_fingerprints = frozenset()  # what the AI line does once it ran the call
    third, _ = await _seam(ctx)
    assert third.type == "approval_required" and second.type == "approval_required"
    assert results[-1]["status"] == "pending_approval"


@pytest.mark.asyncio
async def test_a_yes_that_never_saw_the_flag_raises_a_new_card_not_a_silent_pending(card, monkeypatch) -> None:
    _verifier(monkeypatch, _flagged())
    ctx = _ctx(approved=True)

    message, results = await _seam(ctx)

    assert message.type == "approval_required"
    assert message.metadata["approval_id"] == "card-1" == results[-1]["approval_id"]
    assert card.await_args.args[2] == REASON  # the card carries the reason
    assert ctx.approved_fingerprints == frozenset()  # one yes, one run: the yes is spent


@pytest.mark.asyncio
async def test_a_flag_with_no_card_to_file_ends_the_step_refused(card, monkeypatch) -> None:
    _verifier(monkeypatch, _flagged())
    card.return_value = None

    message, results = await _seam(_ctx())

    assert message.type == "error" and results[-1]["status"] == "error"
    assert REASON in message.content and "did not run" in message.content


@pytest.mark.asyncio
async def test_a_hard_block_is_never_overridden_and_spends_the_yes(card, monkeypatch) -> None:
    _verifier(monkeypatch, _flagged())
    monkeypatch.setattr("autobot_shared.pre_action_verifier_guard.HARD_BLOCK", True)
    ctx = _ctx(approved=True, flag_seen=True)

    message, results = await _seam(ctx)

    assert message.type == "error" and message.metadata["verifier_hard_block"] is True
    assert REASON in message.content and results[-1]["status"] == "error"
    assert ctx.approved_fingerprints == frozenset() and ctx.flag_seen_fingerprints == frozenset()
    card.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_the_reason_is_never_empty_in_the_message_or_the_metadata(card, monkeypatch, approved) -> None:
    _verifier(monkeypatch, _flagged(rationale=""))

    message, results = await _seam(_ctx(approved=approved))

    assert NO_RATIONALE_TEXT in message.content and not message.content.rstrip().endswith(":")
    assert message.metadata["verifier_rationale"] == NO_RATIONALE_TEXT
    assert results[-1]["verifier_rationale"] == NO_RATIONALE_TEXT
    assert card.await_args.args[2] == NO_RATIONALE_TEXT


def test_an_empty_verifier_reply_carries_a_stated_reason() -> None:
    observation = VerifierObservation.from_reply("")

    assert observation.degradation is VerifierDegradation.UNPARSEABLE
    assert observation.rationale == NO_RATIONALE_TEXT


@pytest.mark.asyncio
async def test_the_seam_delegates_to_the_one_enforcer() -> None:
    with patch.object(verifier_flag, "enforce", AsyncMock(return_value=None)) as enforced:
        await enforce_pre_action_verifier(_call(), None, [])

    enforced.assert_awaited_once()
