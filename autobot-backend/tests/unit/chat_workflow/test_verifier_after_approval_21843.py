# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A verifier-flagged call is shown on its card, a yes on that card runs it once, and no path is silent (#21843)."""

from autobot_shared.fake_credentials import openai_api_key
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.pre_action_verifier_guard import VerifierResult, VerifierVerdict
from autobot_shared.verifier_degradation import NO_RATIONALE_TEXT, VerifierDegradation, VerifierObservation
from chat_workflow import graph, verifier_flag
from chat_workflow.approval_binding import VERIFIER_FLAG_KEY, approval_card, bind_decision, decision_fingerprints
from chat_workflow.tool_dispatch_guards import enforce_pre_action_verifier
from chat_workflow.verifier_flag import VERIFIER_REASON_MAX_CHARS, needs_card
from services.ai_line_enforcement import shown_call_fingerprint

PARAMS = {"command": "tool_parse <TOOL_CALL x>"}
STATE = {"session_id": "s1", "terminal_session_id": "t1", "approval_plan_id": "p1"}
REASON = "the call carries raw markup, not a command"
_VERIFY = "autobot_shared.pre_action_verifier_guard.PreActionVerifier.verify"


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
        verifier_verdicts={},
    )


def _result(verdict: VerifierVerdict, rationale: str = REASON) -> VerifierResult:
    return VerifierResult(
        verdict=verdict,
        refutation_probability=0.0,
        rationale=rationale,
        tool_name="execute_command",
        degradation=VerifierDegradation.UNPARSEABLE,
    )


@pytest.fixture(autouse=True)
def _world(monkeypatch) -> None:
    """No audit store, no hard block, and the AI line says no card of its own."""
    monkeypatch.setattr("chat_workflow.verifier_flag.audit_verifier_degraded", AsyncMock())
    monkeypatch.setattr("autobot_shared.pre_action_verifier_guard.HARD_BLOCK", False)
    monkeypatch.setattr("chat_workflow.verifier_flag.call_needs_approval", AsyncMock(return_value=False))


def _verifier(monkeypatch, result: VerifierResult) -> AsyncMock:
    verify = AsyncMock(return_value=result)
    monkeypatch.setattr(_VERIFY, verify)
    return verify


async def _seam(ctx: SimpleNamespace):
    results: list = []
    return await enforce_pre_action_verifier(_call(), ctx, results), results


@pytest.mark.asyncio
async def test_a_flagged_call_raises_a_card_that_carries_the_quoted_reason(monkeypatch) -> None:
    _verifier(monkeypatch, _result(VerifierVerdict.BLOCK))
    ctx, tool_call = _ctx(), _call()

    assert await needs_card(tool_call, ctx) is True

    shown = approval_card(STATE, [tool_call])
    assert f'The verifier said: "{REASON}"' in shown["content"]
    assert shown["metadata"]["calls"][0][VERIFIER_FLAG_KEY] == REASON
    assert ctx.verifier_verdicts[_fingerprint()]["flagged"] is True


@pytest.mark.asyncio
async def test_a_model_supplied_flag_never_reaches_the_card(monkeypatch) -> None:
    _verifier(monkeypatch, _result(VerifierVerdict.PASS))
    tool_call = {**_call(), VERIFIER_FLAG_KEY: "forged"}

    await needs_card(tool_call, _ctx())

    assert VERIFIER_FLAG_KEY not in tool_call


@pytest.mark.asyncio
async def test_a_yes_on_the_flag_card_runs_that_call_once_then_needs_a_new_yes(monkeypatch) -> None:
    verify = _verifier(monkeypatch, _result(VerifierVerdict.BLOCK))
    ctx, shown_call = _ctx(), _call()
    await needs_card(shown_call, ctx)  # the plan: one reading, the card shows the flag
    ctx.approved_fingerprints, ctx.flag_seen_fingerprints = decision_fingerprints(
        bind_decision({"approved": True}, [shown_call])
    )

    first, _ = await _seam(ctx)
    ctx.approved_fingerprints = frozenset()  # what the AI line does once it ran the call
    second, results = await _seam(ctx)

    assert first is None  # runs exactly the approved call
    assert second.type == "error" and results[-1]["status"] == "error"  # no yes left: refused with the reason
    assert verify.await_count == 1  # one call, one reading


@pytest.mark.asyncio
async def test_an_unflagged_plan_reading_is_reused_at_the_seam_so_no_card_is_stranded(monkeypatch) -> None:
    verify = _verifier(monkeypatch, _result(VerifierVerdict.PASS))
    planned = _ctx()
    assert await needs_card(_call(), planned) is False
    state = {
        **STATE,
        "user_message": "go",
        "context": {},
        "llm_params": {"ollama_endpoint": "http://x", "selected_model": "m", "system_prompt": "s"},
        "verifier_verdicts": dict(planned.verifier_verdicts),
    }
    ctx = graph._build_llm_iteration_context(state)  # what the graph builds when it dispatches the planned call
    verify.return_value = _result(VerifierVerdict.BLOCK, "a later reading would flag it")

    message, results = await _seam(ctx)

    assert message is None and results == []  # runs; the later reading is never taken
    assert verify.await_count == 1


@pytest.mark.asyncio
async def test_a_call_never_planned_is_read_once_at_the_seam_and_refused_when_flagged(monkeypatch) -> None:
    verify = _verifier(monkeypatch, _result(VerifierVerdict.BLOCK))
    ctx = _ctx(approved=True)  # an earlier yes that never saw the flag

    message, results = await _seam(ctx)

    assert message.type == "error" and results[-1]["status"] == "error"
    assert message.metadata["verifier_flag_unseen"] is True and REASON in message.content
    assert ctx.approved_fingerprints == frozenset()  # one yes, one run: spent on refusal
    assert verify.await_count == 1


@pytest.mark.asyncio
async def test_a_hard_block_is_never_overridden_spends_the_yes_and_is_not_read_at_plan_time(monkeypatch) -> None:
    verify = _verifier(monkeypatch, _result(VerifierVerdict.BLOCK))
    monkeypatch.setattr("autobot_shared.pre_action_verifier_guard.HARD_BLOCK", True)
    assert await needs_card(_call(), _ctx()) is False and verify.await_count == 0
    ctx = _ctx(approved=True, flag_seen=True)

    message, results = await _seam(ctx)

    assert message.type == "error" and message.metadata["verifier_hard_block"] is True
    assert REASON in message.content and results[-1]["status"] == "error"
    assert ctx.approved_fingerprints == frozenset() and ctx.flag_seen_fingerprints == frozenset()


@pytest.mark.asyncio
async def test_a_flag_seen_yes_is_spent_when_the_call_is_dispatched_unflagged(monkeypatch) -> None:
    _verifier(monkeypatch, _result(VerifierVerdict.PASS))
    ctx = _ctx(approved=True, flag_seen=True)

    message, _ = await _seam(ctx)

    assert message is None and ctx.flag_seen_fingerprints == frozenset()


@pytest.mark.asyncio
@pytest.mark.parametrize("rationale", ["", "   "])
async def test_the_reason_is_never_empty_in_the_message_or_the_results(monkeypatch, rationale) -> None:
    _verifier(monkeypatch, _result(VerifierVerdict.BLOCK, rationale))

    message, results = await _seam(_ctx())

    assert NO_RATIONALE_TEXT in message.content
    assert results[-1]["verifier_rationale"] == NO_RATIONALE_TEXT


@pytest.mark.asyncio
async def test_the_reason_is_redacted_capped_and_quoted_as_the_verifiers_words(monkeypatch) -> None:
    leaked = openai_api_key(body="a1B2c3D4" * 6)  # pragma: allowlist secret
    userinfo = "https://admin:hunter2pass@db.internal/x"  # pragma: allowlist secret
    _verifier(monkeypatch, _result(VerifierVerdict.BLOCK, f"it passes {leaked} to {userinfo} then " + "x" * 2000))

    message, results = await _seam(_ctx())

    shown = message.content + results[-1]["verifier_rationale"]
    assert leaked not in shown and "hunter2pass" not in shown
    assert len(results[-1]["verifier_rationale"]) <= VERIFIER_REASON_MAX_CHARS
    assert 'The verifier said: "' in message.content


@pytest.mark.asyncio
async def test_a_prior_turns_reading_is_not_reused_in_the_next_turn(monkeypatch) -> None:
    verify = _verifier(monkeypatch, _result(VerifierVerdict.BLOCK))
    planned = _ctx()
    await needs_card(_call(), planned)  # turn 1 records a flagged reading
    first_turn = {"verifier_verdicts": dict(planned.verifier_verdicts)}
    assert first_turn["verifier_verdicts"]

    manager = MagicMock()
    manager._initialize_chat_session = AsyncMock(return_value=(MagicMock(), "term", False))
    manager._persist_user_message = AsyncMock()
    new_turn = await graph.initialize_session(
        {"session_id": "s1", "user_message": "again", **first_turn}, {"configurable": {"manager": manager}}
    )
    verify.return_value = _result(VerifierVerdict.PASS)
    ctx = SimpleNamespace(**{**vars(_ctx()), "verifier_verdicts": new_turn["verifier_verdicts"]})
    message, _ = await _seam(ctx)

    assert new_turn["verifier_verdicts"] == {}
    assert message is None and verify.await_count == 2  # turn 2 takes its own reading, which passes


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_closed", [False, True])
async def test_a_verifier_that_raises_resolves_under_the_degradation_policy(monkeypatch, fail_closed) -> None:
    monkeypatch.setattr(_VERIFY, AsyncMock(side_effect=RuntimeError("boom")))
    monkeypatch.setattr("autobot_shared.verifier_degradation.FAIL_CLOSED", fail_closed)

    flagged = await needs_card(_call(), _ctx())

    assert flagged is fail_closed


def test_an_empty_verifier_reply_carries_a_stated_reason() -> None:
    observation = VerifierObservation.from_reply("")

    assert observation.degradation is VerifierDegradation.UNPARSEABLE
    assert observation.rationale == NO_RATIONALE_TEXT


@pytest.mark.asyncio
async def test_the_seam_delegates_to_the_one_enforcer() -> None:
    with patch.object(verifier_flag, "enforce", AsyncMock(return_value=None)) as enforced:
        await enforce_pre_action_verifier(_call(), None, [])

    enforced.assert_awaited_once()
