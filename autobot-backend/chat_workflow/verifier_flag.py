# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The adversarial verifier's flag on a chat tool call: shown on the approval card, bound to the person's yes (#21843).

One call, one verifier reading. At plan time (``needs_card``) the graph reads the verifier once per sensitive call,
records the reading on the iteration context (it travels in the graph state, never on the model-visible call), and
sets the reason on the call so the graph's own approval card shows it. A yes given on that card is recorded as having
seen the flag. At the dispatch seam (``enforce``) the recorded reading is reused: nothing is read twice. Only a call
that never had a plan-time reading is read there. Every path ends in a run or a terminal step; none leaves a pending
step without a card the person can answer in chat:

* a flagged call whose yes saw the flag runs exactly that call once;
* a hard block is refused, whatever was approved;
* any other flagged call is refused with the reason, and the person is told to ask again so its card shows the flag.

One yes, one run: whatever the seam does with a call, the yes it was given is spent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from async_chat_workflow import WorkflowMessage
from autobot_shared import pre_action_verifier_guard as verifier_guard
from autobot_shared.ai_lines import VERIFIED_USER_KEY
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_content
from autobot_shared.tool_catalogue import SENSITIVE_TOOLS, match_tool_name
from autobot_shared.verifier_degradation import NO_RATIONALE_TEXT, VerifierDegradation, degraded_response_blocks
from chat_workflow.approval_binding import VERIFIER_FLAG_KEY
from llm_shared.failover_policy import is_local_provider
from services.ai_line_enforcement import call_needs_approval, shown_call_fingerprint
from services.verifier_audit import audit_verifier_degraded

if TYPE_CHECKING:
    from .models import LLMIterationContext

logger = get_logger(__name__)

#: The verifier's words are model output, so only this many characters of them reach a card, a message or a log.
VERIFIER_REASON_MAX_CHARS = env_int_clamped("VERIFIER_REASON_MAX_CHARS", 300, 1, 4000)  # the registry range


def verifier_reason(result: Any) -> str:
    """The verifier's words as they may be shown: credentials redacted, capped, never blank (the redactor first)."""
    text = redact_content((result.rationale or "").strip())[:VERIFIER_REASON_MAX_CHARS].strip()
    return text or NO_RATIONALE_TEXT


def _args_of(tool_call: dict[str, Any]) -> dict[str, Any]:
    args = tool_call.get("params") or tool_call.get("arguments") or {}
    return args if isinstance(args, dict) else {"value": repr(args)}


def _fingerprint(tool_call: dict[str, Any]) -> str:
    return shown_call_fingerprint(tool_call.get("name", ""), _args_of(tool_call))


def _failed_result(tool_name: str, exc: Exception) -> Any:
    """A verifier that raised resolves under the degradation policy: fail open by default, blocked when fail-closed."""
    blocks = degraded_response_blocks(VerifierDegradation.CALL_FAILED)
    logger.error("[#21843] verifier raised for tool '%s' (%s) — fail_closed=%s", tool_name, type(exc).__name__, blocks)
    return verifier_guard.VerifierResult(
        verdict=verifier_guard.VerifierVerdict.BLOCK if blocks else verifier_guard.VerifierVerdict.SKIP,
        refutation_probability=0.0,
        rationale=f"the verifier raised {type(exc).__name__}",
        tool_name=tool_name,
        degradation=VerifierDegradation.CALL_FAILED,
    )


async def _read(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> dict[str, Any] | None:
    """One verifier reading of a sensitive call, or ``None`` when the verifier does not apply to it."""
    name = tool_call.get("name", "")
    if match_tool_name(name, SENSITIVE_TOOLS) is None or not verifier_guard.pre_action_verifier_enabled():
        return None
    # `session_id` is only an opaque trajectory/log identifier here, so a ctx double without it must not crash.
    task_id = getattr(ctx, "session_id", None) if ctx is not None else None
    try:
        # #23915: the chat turn's model is local, so only local providers see the call. No actor is named: that
        # would drop Ollama from the candidates and leave the call unread whenever the other local one is down.
        verifier = verifier_guard.PreActionVerifier(may_use=is_local_provider)
        result = await verifier.verify(name, _args_of(tool_call), tool_call.get("reason", ""), task_id=task_id)
        await audit_verifier_degraded(
            result, task_id, user_id=(getattr(ctx, "context", None) or {}).get(VERIFIED_USER_KEY)
        )
    except Exception as exc:  # noqa: BLE001 - resolved under the degradation policy, never an escape
        result = _failed_result(name, exc)
    return {
        "flagged": result.verdict == verifier_guard.VerifierVerdict.BLOCK,
        "reason": verifier_reason(result),
        "label": result.evidence_label(),
        "probability": result.refutation_probability,
        "degradation": result.degradation.value,
    }


async def needs_card(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> bool:
    """Plan time: whether the call needs the graph's card, because the AI line holds it or the verifier flags it.

    The reading is recorded on ``ctx`` for the seam, and its reason set on the call (``VERIFIER_FLAG_KEY``) so the
    card shows it even when the AI line holds the call too; that key is set only here, a model's value is dropped.
    A hard block is refused at the seam whatever a card says, so it is neither read nor carded here.
    """
    tool_call.pop(VERIFIER_FLAG_KEY, None)
    if verifier_guard.HARD_BLOCK:
        return await call_needs_approval(tool_call, ctx)
    reading = await _read(tool_call, ctx)
    store = getattr(ctx, "verifier_verdicts", None)
    if reading is not None and store is not None:
        store[_fingerprint(tool_call)] = reading
    flagged = bool(reading and reading["flagged"])
    if flagged:
        tool_call[VERIFIER_FLAG_KEY] = reading["reason"]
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


def _refusal(name: str, reading: dict[str, Any], execution_results: list[dict[str, Any]], note: str, **flags: Any):
    """A terminal ``error`` step: the verifier's words, quoted and marked as its own, and that the call did not run."""
    error = f"Tool '{name}' was refused by the adversarial verifier ({reading['label']}). "
    error += f'The verifier said: "{reading["reason"]}". {note}'
    result = {"tool": name, "status": "error", "error": error, "verifier_rationale": reading["reason"], **flags}
    execution_results.append(result)
    return WorkflowMessage(type="error", content=error, metadata={"tool": name, "error": True, **flags})


def _recorded(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> dict[str, Any] | None:
    """The plan-time reading of exactly this call, if the graph took one."""
    return (getattr(ctx, "verifier_verdicts", None) or {}).get(_fingerprint(tool_call))


async def enforce(
    tool_call: dict[str, Any], ctx: "LLMIterationContext | None", execution_results: list[dict[str, Any]]
) -> WorkflowMessage | None:
    """The dispatch seam: ``None`` lets the call run; a message ends it. The plan-time reading is reused."""
    reading = _recorded(tool_call, ctx) or await _read(tool_call, ctx)
    name = tool_call.get("name", "")
    if reading is None or not reading["flagged"]:
        _spend_yes(tool_call, ctx, keep_line_yes=True)  # a flag-seen yes is spent whenever the call is dispatched
        return None
    if verifier_guard.HARD_BLOCK:
        _spend_yes(tool_call, ctx)
        logger.warning("[#14031] verifier hard-blocked tool '%s' — %s", name, reading["reason"][:120])
        return _refusal(name, reading, execution_results, "It did not run.", verifier_hard_block=True)
    if _flag_was_seen(tool_call, ctx):
        _spend_yes(tool_call, ctx, keep_line_yes=True)  # the AI line consumes its own yes when the call runs
        logger.warning("[#21843] verifier flag on tool '%s' was shown and approved — running it once", name)
        return None
    _spend_yes(tool_call, ctx)
    note = "It did not run: your yes did not cover this flag. Ask again; the approval card will show it."
    return _refusal(name, reading, execution_results, note, verifier_flag_unseen=True)
