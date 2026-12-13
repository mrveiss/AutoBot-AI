# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The adversarial verifier's flag on a chat tool call: shown on the approval card, bound to the person's yes (#21843).

A flagged call (not a hard block) is held for a person. Two places can hold it, and every path ends in a terminal
step or in a pending step with a live card:

* plan time (``needs_card``): the graph's own card is raised with the verifier's reason on it, and a yes given on
  that card is recorded as having seen the flag (``flag_seen`` in the bound decision);
* the dispatch seam (``enforce``): a flag whose yes saw it runs exactly that call once; a flag the yes did not see
  (the AI line's yes of the same call, or a flag the plan-time check did not raise) files a NEW card carrying the
  reason, or ends the step as refused when no card can be filed. A hard block is refused whatever was approved.

One yes, one run: whatever the seam does with a call, the yes it was given is spent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from async_chat_workflow import WorkflowMessage
from autobot_shared import pre_action_verifier_guard as verifier_guard
from autobot_shared.ai_lines import VERIFIED_COMPANY_KEY, VERIFIED_USER_KEY
from autobot_shared.logging_manager import get_logger
from autobot_shared.tool_catalogue import SENSITIVE_TOOLS, match_tool_name
from autobot_shared.verifier_degradation import NO_RATIONALE_TEXT
from chat_workflow.approval_binding import VERIFIER_FLAG_KEY
from services.ai_line_enforcement import call_needs_approval, file_verifier_card, shown_call_fingerprint
from services.verifier_audit import audit_verifier_degraded

if TYPE_CHECKING:
    from .models import LLMIterationContext

logger = get_logger(__name__)


def verifier_reason(result: Any) -> str:
    """The verifier's reason, never blank: a reading with no text says so."""
    return (result.rationale or "").strip() or NO_RATIONALE_TEXT


def _args_of(tool_call: dict[str, Any]) -> dict[str, Any]:
    args = tool_call.get("params") or tool_call.get("arguments") or {}
    return args if isinstance(args, dict) else {"value": repr(args)}


def _fingerprint(tool_call: dict[str, Any]) -> str:
    return shown_call_fingerprint(tool_call.get("name", ""), _args_of(tool_call))


async def _verify(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> Any:
    """The verifier's result for a sensitive call, or ``None`` when the verifier does not apply to it."""
    tool_name = tool_call.get("name", "")
    if match_tool_name(tool_name, SENSITIVE_TOOLS) is None or not verifier_guard.pre_action_verifier_enabled():
        return None
    # `session_id` is only an opaque trajectory/log identifier here, so a ctx double without it must not crash.
    task_id = getattr(ctx, "session_id", None) if ctx is not None else None
    verifier = verifier_guard.PreActionVerifier()
    result = await verifier.verify(tool_name, _args_of(tool_call), tool_call.get("reason", ""), task_id=task_id)
    verified_user = (getattr(ctx, "context", None) or {}).get(VERIFIED_USER_KEY)
    await audit_verifier_degraded(result, task_id, user_id=verified_user)  # #21844: no reading is an audit event
    return result


def _flags(result: Any) -> bool:
    return result is not None and result.verdict == verifier_guard.VerifierVerdict.BLOCK


async def needs_card(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> bool:
    """Plan time: whether the call needs the graph's card, because the AI line holds it or the verifier flags it.

    The verifier runs first so its reason is on the call (``VERIFIER_FLAG_KEY``) when the card is built, even when
    the AI line holds the call too. The key is set only here: a model-supplied value is dropped.
    """
    tool_call.pop(VERIFIER_FLAG_KEY, None)
    result = await _verify(tool_call, ctx)
    flagged = _flags(result) and not verifier_guard.HARD_BLOCK
    if flagged:
        tool_call[VERIFIER_FLAG_KEY] = verifier_reason(result)
    return await call_needs_approval(tool_call, ctx) or flagged


def _spend_yes(tool_call: dict[str, Any], ctx: "LLMIterationContext | None", *, keep_line_yes: bool = False) -> None:
    """Spend the person's yes for this call: one yes, one run. The AI line's own yes is left for it to consume."""
    if ctx is None:
        return
    fingerprint = _fingerprint(tool_call)
    ctx.flag_seen_fingerprints = getattr(ctx, "flag_seen_fingerprints", frozenset()) - {fingerprint}
    if not keep_line_yes:
        ctx.approved_fingerprints = getattr(ctx, "approved_fingerprints", frozenset()) - {fingerprint}


def _flag_was_seen(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> bool:
    """Whether a person said yes to exactly this call on a card that displayed the verifier's flag."""
    fingerprint = _fingerprint(tool_call)
    approved = getattr(ctx, "approved_fingerprints", frozenset())
    return fingerprint in approved and fingerprint in getattr(ctx, "flag_seen_fingerprints", frozenset())


def _end_step(
    name: str, result: Any, execution_results: list[dict[str, Any]], note: str, **flags: Any
) -> WorkflowMessage:
    """A terminal ``error`` step that names the verifier's reason and says the call did not run."""
    error = f"Tool '{name}' was refused by the adversarial verifier ({result.evidence_label()}): "
    error += f"{verifier_reason(result)}. {note}"
    execution_results.append({"tool": name, "status": "error", "error": error, **flags})
    return WorkflowMessage(type="error", content=error, metadata={"tool": name, "error": True, **flags})


def _held_message(name: str, result: Any, card_id: str, execution_results: list[dict[str, Any]]) -> WorkflowMessage:
    """A pending step on a live card (``card_id``) that carries the verifier's reason in text and metadata."""
    reason = verifier_reason(result)
    msg = (
        f"Action '{name}' requires approval before proceeding — the adversarial verifier flagged it "
        f"({result.evidence_label()}): {reason}"
    )
    execution_results.append(
        {
            "tool": name,
            "status": "pending_approval",
            "reason": msg,
            "approval_id": card_id,
            "verifier_rationale": reason,
            "verifier_refutation_probability": result.refutation_probability,
            "verifier_degradation": result.degradation.value,
        }
    )
    meta = {"tool": name, "approval_required": True, "approval_id": card_id, "verifier_rationale": reason}
    return WorkflowMessage(type="approval_required", content=msg, metadata=meta)


async def _hold_on_card(
    tool_call: dict[str, Any], ctx: "LLMIterationContext | None", result: Any, execution_results: list[dict[str, Any]]
) -> WorkflowMessage:
    """A new card carrying the reason, and a pending step on it; with no card to file, a refusal instead."""
    name, context = tool_call.get("name", ""), getattr(ctx, "context", None) or {}
    _spend_yes(tool_call, ctx)
    card_id = await file_verifier_card(
        name,
        _args_of(tool_call),
        verifier_reason(result),
        company_id=context.get(VERIFIED_COMPANY_KEY),  # server-verified, never the request's claim
        user_id=context.get(VERIFIED_USER_KEY),
        requested_by=str(getattr(ctx, "session_id", None) or "chat"),
    )
    if card_id is None:
        note = "No approval card could be raised for it, so it did not run."
        return _end_step(name, result, execution_results, note, verifier_no_card=True)
    logger.warning("[#21843] verifier held tool '%s' on a new card — %s", name, verifier_reason(result)[:120])
    return _held_message(name, result, card_id, execution_results)


async def enforce(
    tool_call: dict[str, Any], ctx: "LLMIterationContext | None", execution_results: list[dict[str, Any]]
) -> WorkflowMessage | None:
    """Run the verifier on a sensitive call at the dispatch seam: ``None`` lets it run, a message ends or holds it."""
    result = await _verify(tool_call, ctx)
    if not _flags(result):
        return None
    name = tool_call.get("name", "")
    if verifier_guard.HARD_BLOCK:
        _spend_yes(tool_call, ctx)
        logger.warning("[#14031] verifier hard-blocked tool '%s' — %s", name, verifier_reason(result)[:120])
        return _end_step(name, result, execution_results, "It did not run.", verifier_hard_block=True)
    if _flag_was_seen(tool_call, ctx):
        _spend_yes(tool_call, ctx, keep_line_yes=True)  # the AI line consumes its own yes when the call runs
        logger.warning("[#21843] verifier flag on tool '%s' was shown and approved — running it once", name)
        return None
    return await _hold_on_card(tool_call, ctx, result, execution_results)
