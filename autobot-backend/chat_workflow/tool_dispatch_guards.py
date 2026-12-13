# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Enforcement gates run at the ``_dispatch_tool_call`` production seam.

Extracted from ``chat_workflow.tool_handler`` (#14495) to keep that module
under its file-size ceiling. Every function here is a pure seam guard —
none touch ``self`` in their original form, so this module carries no state
of its own; ``ToolHandlerMixin`` keeps thin delegating methods (same names,
minus the leading underscore here) so the ``_dispatch_tool_call`` call sites
and existing test monkey-patches (``mixin._enforce_forbidden_work = ...``)
are unaffected. See ``tool_handler.py::_dispatch_tool_call`` for the calling
order and the "return the message before the guarded call" contract each
one honors.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Collection

from async_chat_workflow import WorkflowMessage
from autobot_shared.ai_lines import (
    CONVERSATION_TOOLS,
    VERIFIED_COMPANY_KEY,
    VERIFIED_USER_KEY,
    declared_categories_of,
    resolve_scope,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.tool_catalogue import SENSITIVE_TOOLS, match_tool_name, tool_effect
from autobot_shared.verifier_degradation import NO_RATIONALE_TEXT
from chat_workflow import limits
from llc.agent_tools import LLC_TOOL_NAMES
from services.verifier_audit import audit_verifier_degraded

if TYPE_CHECKING:
    from .models import LLMIterationContext

logger = get_logger(__name__)


def enforce_forbidden_work(
    tool_call: dict[str, Any],
    ctx: "LLMIterationContext | None",
    execution_results: list[dict[str, Any]],
) -> WorkflowMessage | None:
    """Hard-block a tool the acting agent's forbidden_work manifest forbids (GH#11145).

    Resolves the acting agent id from ``ctx.agent_context`` and matches the tool
    against that agent's manifest via the shared ``match_forbidden_tool`` matcher.
    Records the failure in ``execution_results`` and returns an error
    ``WorkflowMessage`` when the tool is forbidden, else ``None``.

    An empty manifest here means exactly one thing (GH#13588): there is no agent
    identity on the ctx, i.e. the plain ungoverned chat agent, or the id names a
    declared executor. An id the registry does not recognise resolves to the
    default boundary rather than to nothing, so a typo cannot buy free rein.
    """
    from orchestration.agent_registry import match_forbidden_tool, resolve_forbidden_tools

    agent_id = ctx.agent_context.agent_id if (ctx is not None and ctx.agent_context is not None) else None
    forbidden = resolve_forbidden_tools(agent_id)
    # #16950: a boundary inherited from a delegating parent binds this run too.
    inherited = getattr(ctx, "authority", None) if ctx is not None else None
    if inherited is not None:
        forbidden = forbidden | inherited.forbidden_tools
    if not forbidden:
        return None
    tool_name = tool_call.get("name", "")
    matched = match_forbidden_tool(tool_name, forbidden)
    if matched is None:
        return None
    error = f"Tool '{tool_name}' is forbidden by agent '{agent_id}' capability manifest (matched '{matched}')"
    logger.warning(
        "[GH#11145] Blocked forbidden tool '%s' for agent '%s' (matched '%s')",
        tool_name,
        agent_id,
        matched,
    )
    execution_results.append({"tool": tool_name, "status": "error", "error": error, "forbidden_by_manifest": True})
    return WorkflowMessage(
        type="error",
        content=error,
        metadata={"tool": tool_name, "error": True, "forbidden_by_manifest": True},
    )


def enforce_config_protection(
    tool_call: dict[str, Any],
    execution_results: list[dict[str, Any]],
) -> WorkflowMessage | None:
    """Block a write that would weaken a linter/formatter config (GH#11177).

    Reuses the dependency-free ``autobot_shared.config_guard`` matcher against
    the tool's target path (``params`` for built-in tools, ``arguments`` for
    MCP). Records the failure and returns an error ``WorkflowMessage`` when the
    target is a protected config, else ``None``. ``AUTOBOT_ALLOW_CONFIG_EDITS``
    opts out.
    """
    from autobot_shared.config_guard import config_edits_allowed, protected_config_for

    if config_edits_allowed():
        return None
    args = tool_call.get("params") or tool_call.get("arguments") or {}
    matched = protected_config_for(tool_call.get("name", ""), args)
    if matched is None:
        return None
    tool_name = tool_call.get("name", "")
    error = (
        f"Editing linter/formatter config '{matched}' is blocked (config-protection): "
        f"fix the code to satisfy the gate instead of weakening it. "
        f"Set AUTOBOT_ALLOW_CONFIG_EDITS=1 for an intentional change."
    )
    logger.warning("[GH#11177] Blocked config-protection write to '%s' (tool '%s')", matched, tool_name)
    execution_results.append({"tool": tool_name, "status": "error", "error": error, "config_protection": True})
    return WorkflowMessage(
        type="error",
        content=error,
        metadata={"tool": tool_name, "error": True, "config_protection": True},
    )


def enforce_fact_forcing(
    tool_call: dict[str, Any],
    ctx: "LLMIterationContext | None",
    execution_results: list[dict[str, Any]],
) -> WorkflowMessage | None:
    """Block the first edit to an existing, uninvestigated file (GH#11178).

    Records this call's read/grep target on the turn-scoped investigated set
    (``ctx.context``), then blocks an edit to an existing file not yet read
    this turn. New files are never blocked; the block self-clears once the
    agent reads the file. Off unless ``AUTOBOT_FACT_FORCING`` is set, and a
    no-op without a ``ctx`` to carry the per-turn state.
    """
    from autobot_shared.fact_forcing_guard import (
        fact_forcing_env_enabled,
        record_investigation,
        uninvestigated_edit_path,
    )

    if not fact_forcing_env_enabled() or ctx is None:
        return None
    investigated: set[str] = ctx.context.setdefault("_fact_forcing_investigated", set())
    name = tool_call.get("name", "")
    args = tool_call.get("params") or tool_call.get("arguments") or {}
    record_investigation(name, args, investigated)
    path = uninvestigated_edit_path(name, args, investigated)
    if path is None:
        return None
    error = (
        f"Editing '{path}' is blocked (fact-forcing): read the file and its "
        f"importers/call-sites first so the change is grounded, then retry."
    )
    logger.warning("[GH#11178] Blocked fact-forcing edit to '%s' (tool '%s')", path, name)
    execution_results.append({"tool": name, "status": "error", "error": error, "fact_forcing": True})
    return WorkflowMessage(
        type="error",
        content=error,
        metadata={"tool": name, "error": True, "fact_forcing": True},
    )


def _verifier_reason(result: Any) -> str:
    """The verifier's reason, never blank: a reading with no text says so (#21843)."""
    return (result.rationale or "").strip() or NO_RATIONALE_TEXT


def _person_approved_call(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> bool:
    """Whether a person already said yes to exactly this call (#21843); the yes is not consumed here."""
    from services.ai_line_enforcement import shown_call_fingerprint

    approved = getattr(ctx, "approved_fingerprints", frozenset())
    return bool(approved) and shown_call_fingerprint(tool_call.get("name", ""), _call_params(tool_call)) in approved


def _refused_after_approval(tool_name: str, result: Any, execution_results: list[dict[str, Any]]) -> WorkflowMessage:
    """End the step as refused: a person's yes was given and a second hold would have no card to answer (#21843).

    The verifier still blocks the call; the model and the person read why, as a failed step, not a pending one.
    """
    error = (
        f"Tool '{tool_name}' was approved by you but refused by the adversarial verifier "
        f"({result.evidence_label()}): {_verifier_reason(result)}. It did not run."
    )
    logger.warning("[#21843] verifier refused approved tool '%s' — %s", tool_name, _verifier_reason(result)[:120])
    execution_results.append({"tool": tool_name, "status": "error", "error": error, "verifier_refused_approved": True})
    return WorkflowMessage(
        type="error",
        content=error,
        metadata={"tool": tool_name, "error": True, "verifier_refused_approved": True},
    )


async def enforce_pre_action_verifier(
    tool_call: dict[str, Any],
    ctx: "LLMIterationContext | None",
    execution_results: list[dict[str, Any]],
) -> WorkflowMessage | None:
    """Run the adversarial pre-action verifier on a sensitive tool call (#14031).

    ``PreActionVerifier`` (#10547) existed only inside the dormant ``AgentLoop``
    (no production caller — #13587/#14031); this is its first production
    caller. Scope matches the original: only tools in the canonical
    ``SENSITIVE_TOOLS`` set are verified, the same set ``AgentLoop._sensitive_tool_name``
    gated on. Gated on ``pre_action_verifier_enabled``, resolved through the
    guard profile (defaults ``True`` — ``agent_loop/types.py:266``).

    A BLOCK verdict with ``VERIFIER_HARD_BLOCK=1`` hard-blocks the call,
    preserving the original semantics exactly. Without hard-block, the call
    is held pending approval with the verifier's rationale attached — the
    same ``pending_approval`` shape ``enforce_ai_line`` already
    uses at this seam. A broken or unavailable verifier fails open
    (SKIP/PASS via ``PreActionVerifier.verify``) and never blocks the loop.
    """
    from autobot_shared.pre_action_verifier_guard import (
        HARD_BLOCK,
        PreActionVerifier,
        VerifierVerdict,
        pre_action_verifier_enabled,
    )

    tool_name = tool_call.get("name", "")
    if match_tool_name(tool_name, SENSITIVE_TOOLS) is None:
        return None
    if not pre_action_verifier_enabled():
        return None

    args = tool_call.get("params") or tool_call.get("arguments") or {}
    if not isinstance(args, dict):
        args = {"value": repr(args)}
    reason = tool_call.get("reason", "")
    # `session_id` is only used as an opaque trajectory/log identifier here —
    # optional like `requires_approval_before` above, so a ctx double missing
    # it (as several existing seam tests use) must not crash the guard.
    task_id = getattr(ctx, "session_id", None) if ctx is not None else None

    result = await PreActionVerifier().verify(tool_name, args, reason, task_id=task_id)
    verified_user = (getattr(ctx, "context", None) or {}).get(VERIFIED_USER_KEY)
    await audit_verifier_degraded(result, task_id, user_id=verified_user)  # #21844: no reading is an audit event
    if result.verdict != VerifierVerdict.BLOCK:
        return None

    if HARD_BLOCK:
        error = (
            f"Tool '{tool_name}' was hard-blocked by the adversarial verifier "
            f"({result.evidence_label()}): {_verifier_reason(result)}"
        )
        logger.warning("[#14031] verifier hard-blocked tool '%s' — %s", tool_name, result.rationale[:120])
        execution_results.append({"tool": tool_name, "status": "error", "error": error, "verifier_hard_block": True})
        return WorkflowMessage(
            type="error",
            content=error,
            metadata={"tool": tool_name, "error": True, "verifier_hard_block": True},
        )

    if _person_approved_call(tool_call, ctx):
        return _refused_after_approval(tool_name, result, execution_results)

    # #17306: `evidence_label` says `degradation=call_failed` rather than
    # `prob=0.00` when the block came from the degraded-response policy — a
    # fail-closed block is not a verifier reading of zero.
    msg = (
        f"Action '{tool_name}' requires approval before proceeding — the adversarial "
        f"verifier flagged it ({result.evidence_label()}): {_verifier_reason(result)}"
    )
    logger.warning("[#14031] verifier held tool '%s' pending approval — %s", tool_name, result.rationale[:120])
    execution_results.append(
        {
            "tool": tool_name,
            "status": "pending_approval",
            "reason": msg,
            "verifier_rationale": result.rationale,
            "verifier_refutation_probability": result.refutation_probability,
            "verifier_degradation": result.degradation.value,
        }
    )
    return WorkflowMessage(
        type="approval_required",
        content=msg,
        metadata={
            "tool": tool_name,
            "approval_required": True,
            "verifier_rationale": result.rationale,
        },
    )


def enforce_repetition(
    tool_call: dict[str, Any],
    ctx: "LLMIterationContext | None",
    execution_results: list[dict[str, Any]],
) -> WorkflowMessage | None:
    """Halt a looping or stagnating agent at the live seam (#13590).

    The guard existed in ``agent_loop/`` and ran nowhere; the live path had
    only a prompt sentence and a counter for *malformed* calls. Counting is
    keyed on ``(call fingerprint, result hash)``, so a polling loop whose
    result moves is never halted — only a call reproducing a result it
    already has.

    State lives on ``ctx.context``, which is per-turn and per-session; the
    seam is concurrent across sessions, so nothing here may be module-global.
    A missing ``ctx`` is a no-op, matching the other enforcers.
    """
    from autobot_shared.repetition_guard import (  # noqa: PLC0415
        REPETITION_STATE_KEY,
        STAGNATION_STATE_KEY,
        repetition_halt_reason,
        stagnation_halt_reason,
    )

    if ctx is None:
        return None

    rep_state = ctx.context.setdefault(REPETITION_STATE_KEY, {})
    reason = repetition_halt_reason(tool_call, execution_results, rep_state)
    halt_kind = "repetition_halt"

    if reason is None:
        # Repetition catches one call re-issued; stagnation catches a run of
        # different calls whose results say nothing new. Distinct reasons,
        # because "you are repeating a call" and "you are learning nothing"
        # ask the agent for different corrections.
        stag_state = ctx.context.setdefault(STAGNATION_STATE_KEY, {})
        reason = stagnation_halt_reason(execution_results, stag_state)
        halt_kind = "stagnation_halt"

    if reason is None:
        return None

    name = tool_call.get("name", "")
    execution_results.append({"tool": name, "status": "error", "error": reason, halt_kind: True})
    return WorkflowMessage(
        type="error",
        content=reason,
        metadata={"tool": name, "error": True, halt_kind: True},
    )


def _call_params(tool_call: dict[str, Any]) -> dict[str, Any]:
    params = tool_call.get("params") or tool_call.get("arguments") or {}
    return params if isinstance(params, dict) else {"value": repr(params)}


def _params_anchor(tool_call: dict[str, Any]) -> Any:
    """The call's own params object: shared by the copy ``_try_mcp_dispatch`` makes of the call (a shallow copy).

    Two calls with equal params are different objects, so the anchor tells a call from its repeat (#22283).
    ``None`` only for params that are not a dict; ``_grant_second_pass`` records no grant for those.
    """
    found = [raw for raw in (tool_call.get("params"), tool_call.get("arguments")) if isinstance(raw, dict)]
    return next((raw for raw in found if raw), found[0] if found else None)


def _is_granted_repeat(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> bool:
    """Spend this call's grant (#22283); any other call passing through voids it, so it never outlives its call.

    A call that is not the granted repeat starts clean: the model's call never carries the person-approved marker.
    """
    from services.ai_line_enforcement import shown_call_fingerprint

    grant = getattr(ctx, "consumed_grant", None)
    if grant is not None:
        ctx.consumed_grant = None
        shown = shown_call_fingerprint(tool_call.get("name", ""), _call_params(tool_call))
        if grant[0] == shown and grant[1] is _params_anchor(tool_call):
            return True
    tool_call.pop(COMMAND_APPROVED_KEY, None)  # a person's yes sets it later; the model's call never does
    return False


#: Set on a held ``execute_command`` call: the terminal queues it whatever its own rules say (#19951).
COMMAND_FORCE_APPROVAL_KEY = "force_approval"
#: Set on an ``execute_command`` call a person already said yes to in the graph's interrupt (#21959): the
#: terminal's own hold must not ask again. Only the dispatch seam sets it; a model-supplied value is dropped.
COMMAND_APPROVED_KEY = "person_approved"


def _carry_person_approval(tool_call: dict[str, Any], ctx: "LLMIterationContext | None", is_command: bool) -> bool:
    """Consume the person's yes for the call it approved -- the one place every tool kind passes (#22283).

    The fingerprint binds the yes to the call's tool and raw params, so it never covers a different call.
    The yes is consumed by the call it covers, so a repeat of the same call is held again, whatever the tool.
    An ``execute_command`` call is also marked (#21959) so the terminal's own hold does not ask a second time.
    Returns whether a fingerprint was consumed.
    """
    from services.ai_line_enforcement import shown_call_fingerprint

    shown = shown_call_fingerprint(tool_call.get("name", ""), _call_params(tool_call))
    approved = getattr(ctx, "approved_fingerprints", frozenset())
    if shown in approved:
        if is_command:
            tool_call[COMMAND_APPROVED_KEY] = True
        ctx.approved_fingerprints = approved - {shown}  # one yes, one run: a duplicate call is held again
        return True
    return False


async def _grant_second_pass(tool_call: dict[str, Any], ctx: "LLMIterationContext | None") -> None:
    """Let the call just run-approved pass its second enforcement once -- only a tool that takes one (#22283).

    The MCP registry is the only route that enforces again (``_try_mcp_dispatch``); a grant for any other tool
    would never be spent and would run its next identical call unasked. Membership is the registry's own answer.
    """
    from services.ai_line_enforcement import shown_call_fingerprint
    from services.mcp_dispatch import get_mcp_dispatcher

    name = tool_call.get("name", "")
    try:
        in_registry = await get_mcp_dispatcher().has_tool(name)
    except Exception as exc:  # noqa: BLE001 - unreadable registry: no grant, the second pass holds the call
        logger.warning("MCP registry unreadable while granting %r its second pass: %s", name, exc)
        return
    if not in_registry:
        return
    if tool_call.get("params") is None and tool_call.get("arguments") is None:
        tool_call["params"] = {}  # a param-less call still gets an object only it holds (#22283)
    if (anchor := _params_anchor(tool_call)) is not None:
        ctx.consumed_grant = (shown_call_fingerprint(name, _call_params(tool_call)), anchor)


async def _settle_run(tool_call: dict[str, Any], ctx: "LLMIterationContext | None", is_command: bool) -> None:
    """A RUN verdict: consume the person's yes; a non-command call that used it earns its second pass (#22283)."""
    if _carry_person_approval(tool_call, ctx, is_command) and not is_command:
        await _grant_second_pass(tool_call, ctx)


def is_held_message(message: Any) -> bool:
    """Whether *message* reports a call held for a person: the line's hold, or an MCP bridge's request."""
    metadata = getattr(message, "metadata", None) or {}
    return getattr(message, "type", None) == "approval_required" or metadata.get("approval_required") is True


async def enforce_ai_line(
    tool_call: dict[str, Any],
    ctx: "LLMIterationContext | None",
    execution_results: list[dict[str, Any]],
) -> WorkflowMessage | None:
    """Resolve the tool action's AI line at the live seam (#18430; subsumes GH#11160's work-item hold).

    Lines, approval baseline (#18294), ``requires_approval_before`` (GH#11160), learned rules (#16840): one
    decision in ``services.ai_line_enforcement`` -- this seam adds none.
    Line 1 -> ``None`` (the call runs; the point reports it). Line 2 -> held with a pending approval. Line 3 ->
    refused. A missing ``ctx`` still enforces, with no company and no declared categories.
    """
    from services.ai_line_enforcement import TERMINAL_TOOL, Outcome, enforce_line, turn_requires_approval

    tool_name = tool_call.get("name", "")
    is_command = tool_name == TERMINAL_TOOL
    if _is_granted_repeat(tool_call, ctx):
        return None  # already run-approved by its first enforcement this dispatch; nothing more is consumed
    context = getattr(ctx, "context", None) or {}
    verdict = await enforce_line(
        tool_name=tool_name,
        params=_call_params(tool_call),
        company_id=context.get(VERIFIED_COMPANY_KEY),  # server-verified, never the request's claim
        user_id=context.get(VERIFIED_USER_KEY),  # the personal scope of a user with no company
        requested_by=str(getattr(ctx, "session_id", None) or "chat"),
        surface="chat_tool",
        declared_categories=declared_categories_of(ctx),
        role_requires_approval=turn_requires_approval(tool_name, ctx),  # #20195: an attachment turn gates every call
        learned_rules_apply=not turn_requires_approval(tool_name, ctx),  # a learned rule never lifts it (#16840)
        approved_fingerprints=getattr(ctx, "approved_fingerprints", frozenset()),
        hold_in_approvals=not is_command,
        floor_waived=bool(getattr(ctx, "attachment_floor_waived", False)),  # #20195: the trail names the setting
    )
    if verdict.outcome is Outcome.RUN:
        await _settle_run(tool_call, ctx, is_command)
        return None
    if is_command and verdict.outcome is Outcome.HOLD:
        # #19951: the terminal's queue is the hold that can run the command: its approval card, its execution,
        # its output back to the model. This key can only tighten, so a model setting it merely asks for a person.
        tool_call[COMMAND_FORCE_APPROVAL_KEY] = True
        return None
    refused = verdict.outcome is Outcome.REFUSE
    meta = {
        "tool": tool_name,
        "line": verdict.resolution.line.value,
        "category": verdict.resolution.floor_category,
        "approval_id": verdict.approval_id,
        "work_item_id": getattr(ctx, "work_item_id", None),
    }
    logger.warning("[#18430] %s tool '%s' on line %s", verdict.outcome.value, tool_name, verdict.resolution.line.rank)
    execution_results.append(
        {"tool": tool_name, "status": "error" if refused else "pending_approval", "reason": verdict.message, **meta}
    )
    return WorkflowMessage(
        type="error" if refused else "approval_required",
        content=verdict.message,
        metadata={**meta, "error": refused, "approval_required": not refused},
    )


async def is_registered_tool(tool_name: str, builtin_names: Collection[str]) -> bool:
    """Whether *tool_name* is a builtin, a catalogued tool, or in the MCP registry (#18430).

    A name registered nowhere is not an action and has no line; the dispatcher reports it as an unknown tool.
    Fails closed: a registry that cannot be read counts as registered, so the AI line still applies.
    """
    if tool_name in builtin_names or tool_name in LLC_TOOL_NAMES or tool_name in CONVERSATION_TOOLS:
        return True
    if tool_effect(tool_name) is not None:
        return True
    try:
        from services.mcp_dispatch import get_mcp_dispatcher

        return await get_mcp_dispatcher().has_tool(tool_name)
    except Exception as exc:  # noqa: BLE001 - unreadable registry: keep the line
        logger.warning("MCP registry unreadable while checking %r: %s", tool_name, exc)
        return True


def unknown_tool_error(
    tool_name: str,
    ctx: "LLMIterationContext | None",
    execution_results: list[dict[str, Any]],
    uniform_builtin_tools: Collection[str],
) -> WorkflowMessage:
    """The error for an unknown tool call (#2305, #2310), moved here unchanged from ``ToolHandlerMixin``."""
    # GH#11489: derive from the routing SSOT so the hint never drifts.
    known_tools = sorted({"respond", "delegate"} | set(uniform_builtin_tools))
    if ctx is not None:
        ctx.consecutive_invalid_tool_calls += 1
    consecutive = ctx.consecutive_invalid_tool_calls if ctx is not None else 0
    error_msg = f'Error: Tool "{tool_name}" not found. Available tools: {", ".join(known_tools)}'
    logger.warning(
        "[Issue #2305] Unknown tool call reported to agent: %s (consecutive_invalid=%d of limit %d)",
        tool_name,
        consecutive,
        limits.INVALID_CALL_LIMIT,
    )
    execution_results.append({"tool": tool_name, "status": "error", "error": error_msg})
    return WorkflowMessage(
        type="error", content=error_msg, metadata={"message_type": "unknown_tool", "tool_name": tool_name}
    )


NO_VERIFIED_COMPANY_ERROR = (
    "This tool changes a company's work objects and needs a verified company; there is none for this session."
)


def llc_scope_error(tool_name: str, company_id: Any, execution_results: list[dict[str, Any]]) -> WorkflowMessage | None:
    """Refuse an LLC work-object tool that has no verified company to scope it by (#18430).

    ``company_id`` must be the AUTHENTICATED company, never the request's own claim; absent or malformed is a
    refusal, not a fall-through to the user's personal scope (a personal scope owns no company work objects).
    """
    if resolve_scope(company_id, None) is not None:
        return None
    execution_results.append({"tool": tool_name, "status": "error", "error": NO_VERIFIED_COMPANY_ERROR})
    return WorkflowMessage(type="error", content=NO_VERIFIED_COMPANY_ERROR, metadata={"tool": tool_name, "error": True})


def enforce_peer_messages(ctx: "LLMIterationContext | None") -> None:
    """Drain the "chat" role's peer inbox into `ctx.context` at this seam (#16948).

    Never blocks: a peer message is context, never an instruction (#16946
    owner ruling) -- any tool call it prompts still goes through every gate
    above, exactly as it would for a human-typed message. A no-op without a
    `ctx` to carry the drained messages onto.
    """
    if ctx is None:
        return None
    from protocols.agent_kind import AgentKind
    from protocols.peer_inbox import get_peer_inbox_directory

    drained = get_peer_inbox_directory().inbox_for(kind=AgentKind.AI_STACK, tenant_id=None, name="chat").drain()
    if drained:
        ctx.context.setdefault("peer_messages", []).extend(e.to_dict() for e in drained)
    return None
