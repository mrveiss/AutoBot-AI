# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Governed subagent delegation runner (GH#11207).

Wires the (previously unwired) ``delegate`` tool to an isolated subagent runner:
a delegated subtask runs as a *governed autonomous agent* whose ``forbidden_work``
manifest constrains it — agent autonomy with backend-enforced oversight, without
re-entering the chat pipeline.

Provider-agnostic by design: ``run_delegated_subtask`` dispatches to a named
engine. Two engines ship:

- **claude_code** — an ``ExecutionBackend`` that runs its own tool loop out of
  process, governed via ``--disallowedTools`` mapped from the profile (GH#11188).
  NOTE: this engine is out-of-process; ``delegation_depth`` is passed as metadata
  but cannot be enforced inside the subprocess. The depth bound therefore only
  prevents *this process* from initiating a delegation beyond MAX_DELEGATION_DEPTH.
  Recursive delegation inside the claude_code subprocess is blocked by the
  ``--disallowedTools`` list NOT including a ``delegate`` tool (it is an AutoBot
  internal, not a claude_code native tool), so the subprocess cannot self-delegate.
- **internal** — AutoBot's own LLM driving the production continuation loop, so
  the subagent's tools flow through the ``_dispatch_tool_call`` seam and inherit
  ``forbidden_work`` enforcement for free. Runs in process, so it also threads an
  incremented ``delegation_depth`` — a nested ``delegate`` is depth-bounded here.

OFF by default (``AUTOBOT_DELEGATION_ENABLED``) so the live chat path is unchanged
until delegation is explicitly enabled and validated.

Enablement / validation plan
-----------------------------
Check all items before flipping ``AUTOBOT_DELEGATION_ENABLED=true`` in production:

- [ ] Flag: ``AUTOBOT_DELEGATION_ENABLED`` remains OFF (default); enable per-env.
- [ ] Depth bound: ``AUTOBOT_MAX_DELEGATION_DEPTH`` (default 2) is enforced in
      ``run_delegated_subtask`` before any engine is invoked.  Verify via the
      ``test_run_delegated_subtask_depth_guard`` test.
- [ ] Per-turn subtask limit: ``AUTOBOT_MAX_DELEGATIONS_PER_TURN`` (default 5)
      is enforced in ``handle_delegation`` before calling
      ``run_delegated_subtask``.  Verify via ``test_delegate_tool_per_turn_limit``.
- [ ] Forbidden-work on internal engine: ``agent_context.agent_id`` is set on the
      ``LLMIterationContext`` so every tool call goes through ``_enforce_forbidden_work``
      at the ``_dispatch_tool_call`` seam. Verified by ``test_internal_engine_governs_and_bounds_depth``.
- [ ] Forbidden-work on claude_code engine: ``forbidden_to_claude_tools`` maps tokens
      to ``--disallowedTools``; out-of-process subprocess cannot call AutoBot's
      ``delegate`` tool (it is not a claude_code native tool, so no recursive loop).
      Verified by ``test_claude_code_engine_passes_disallowed_from_forbidden_work`` and
      ``test_shipped_research_agent_has_no_fail_open_tokens``.
- [ ] Observability: delegation dispatch emits an INFO log with engine, depth,
      parent_agent_id, and child agent_type (in ``run_delegated_subtask``).  Check
      log output for the ``[GH#11266]`` tag before enabling.
- [ ] Smoke-test: enable flag in staging, send one research task, confirm INFO log
      appears, depth-limit rejects a manually crafted depth=MAX request, and the
      per-turn limit fires after MAX delegations in a single turn.
"""

import time
from typing import Any, Awaitable, Callable, Dict, List

from autobot_shared import tool_catalogue as _tc
from autobot_shared.ai_lines import DECLARED_CATEGORIES_KEY
from autobot_shared.env_utils import env_flag, env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from chat_workflow.run_authority import NO_INHERITANCE, Inheritance, gated_tools
from chat_workflow.session_role import DEFAULT_AUTH_ROLE

logger = get_logger(__name__)

# Master switch — delegate tool keeps its current (record-only) behaviour when off.
DELEGATION_ENABLED: bool = env_flag("AUTOBOT_DELEGATION_ENABLED", default=False)
# Bound on how deep delegation may nest (defence against runaway delegation).
MAX_DELEGATION_DEPTH: int = env_int("AUTOBOT_MAX_DELEGATION_DEPTH", default=2)
# Max number of ``delegate`` calls allowed per LLM turn (defence against fan-out).
MAX_DELEGATIONS_PER_TURN: int = env_int("AUTOBOT_MAX_DELEGATIONS_PER_TURN", default=5)

# AutoBot ``forbidden_work`` token → claude_code CLI tool name to disallow. claude_code
# exposes coarse tools (Bash/Edit/Write), so shell/infra/file-mutation tokens collapse
# onto them. The token lists are NOT duplicated here — they are derived from the
# canonical atoms in ``autobot_shared/tool_catalogue.py`` so a token added there is
# covered automatically (no drift / fail-open). ``write_file``/``edit_file`` map to the
# dedicated Write/Edit tools; every other file-mutation + all shell/infra/terminal
# tokens collapse onto Bash. An unmapped token is simply not disallowed (the profile's
# other tokens still constrain the agent).
_FILE_TOOL_FOR: Dict[str, str] = {"write_file": "Write", "edit_file": "Edit"}
_BASH_TOKENS: "frozenset[str]" = frozenset(
    _tc.INFRA_AND_SHELL_TOOLS
    + _tc.TERMINAL_TOOLS
    + _tc.FILE_DELETE_TOOLS
    + tuple(t for t in _tc.FILE_WRITE_TOOLS if t not in _FILE_TOOL_FOR)
)


def _claude_tool_for(token: str) -> "str | None":
    """Canonical ``forbidden_work`` token → claude_code tool name (or ``None``)."""
    if token in _FILE_TOOL_FOR:
        return _FILE_TOOL_FOR[token]
    return "Bash" if token in _BASH_TOKENS else None


def _declared_for_child(own_categories: "List[str] | set[str]", inherited: Inheritance) -> Dict[str, List[str]]:
    """The child's declared-categories stamp: its own plus its parent's; nothing when the parent had none (#19957)."""
    if inherited.declared_categories is None:
        return {}
    return {DECLARED_CATEGORIES_KEY: sorted(set(own_categories) | set(inherited.declared_categories))}


def forbidden_to_claude_tools(forbidden: "frozenset[str] | list[str]") -> List[str]:
    """Map a profile's ``forbidden_work`` tokens to claude_code ``--disallowedTools``."""
    return sorted({tool for tool in (_claude_tool_for(f) for f in forbidden) if tool})


def claude_tools_refusing(boundary: "frozenset[str]", held: "frozenset[str]") -> List[str]:
    """claude_code ``--disallowedTools`` for a profile *boundary* plus the tokens a parent *holds* (#16950).

    An unmappable token means different things on the two paths. In a profile
    boundary it is left undisallowed, and the boundary's other tokens still constrain
    the agent: the accepted behaviour. A token the parent holds (gated for a human,
    or forbidden to it) has no such fallback. ``git push``, ``curl`` and the rest are
    reachable through ``Bash``, so a held token with no finer claude tool takes
    ``Bash`` away. The held action then happens in the parent, with a human.
    """
    tools = set(forbidden_to_claude_tools(boundary | held))
    if any(_claude_tool_for(token) is None for token in held):
        tools.add("Bash")
    return sorted(tools)


async def _run_claude_code_subagent(
    task: str, agent_type: str, depth: int, auth_role: str = DEFAULT_AUTH_ROLE, inherited: Inheritance = NO_INHERITANCE
) -> str:
    """Run *task* as a governed claude_code subagent; return its output.

    #16950: the subprocess runs its own tool loop and cannot ask for approval, so
    the parent's approval-gated tools are refused there, alongside both boundaries.
    A held token claude_code has no finer tool for takes ``Bash`` away
    (``claude_tools_refusing``).
    Its only other reach is AutoBot's MCP server, which exposes knowledge, memory
    and agent-list reads only (mcp_server/autobot_server.py), so nothing gated or
    forbidden is reachable that way.
    """
    from orchestration.agent_registry import resolve_forbidden_tools
    from services.execution.base_backend import ExecutionTask
    from services.execution.claude_code_backend import build_claude_code_backend

    if inherited.approve_every_call:  # #20195: an out-of-process engine cannot ask per call, so it does not run
        raise ValueError("a claude_code subagent cannot run on a turn with attached files: it cannot ask per call")
    parent = inherited.authority
    held = parent.forbidden_tools | gated_tools(parent.approval_gates)
    disallowed = claude_tools_refusing(resolve_forbidden_tools(agent_type), held)
    exec_task = ExecutionTask(
        task_id=f"delegate-{agent_type}-d{depth}",
        code=task,
        # ``delegation_depth`` is informational for the external claude_code engine
        # (it runs out-of-process, so its own ctx never reads this back). Recursion
        # depth is only enforced for delegation initiated within one AutoBot process.
        metadata={"disallowed_tools": disallowed, "delegation_depth": depth + 1},
    )
    logger.info("delegation: claude_code subagent agent=%s depth=%d disallowed=%s", agent_type, depth, disallowed)
    result = await build_claude_code_backend().execute(exec_task)
    return result.stdout or result.stderr or ""


async def _subagent_target(manager: Any, default_model: str) -> Dict[str, str]:
    """The model a subagent runs on and the ``/api/generate`` URL it posts to, as the chat turn resolves them.

    Raises ``ProviderTurnRefused`` while the provider switch points away from Ollama (#23730).
    """
    from services.llm_default_route import ollama_turn_model

    model = await ollama_turn_model(default_model, named=False)
    endpoint = await manager._resolve_ollama_endpoint(model)  # SLM discovery first, as the turn (#18357)
    return {"selected_model": model, "ollama_endpoint": endpoint}


async def _run_internal_subagent(
    task: str, agent_type: str, depth: int, auth_role: str = DEFAULT_AUTH_ROLE, inherited: Inheritance = NO_INHERITANCE
) -> str:
    """Run *task* as a governed **internal-LLM** subagent; return its final text.

    Drives the production continuation loop (``_execute_llm_continuation_loop``) with
    a governed ``LLMIterationContext``: setting ``agent_context.agent_id`` makes every
    tool the subagent calls pass through ``_dispatch_tool_call``'s ``forbidden_work``
    enforcement. ``delegation_depth`` is placed on the ctx so an in-loop ``delegate``
    call is depth-bounded. No DB/session is created — the loop runs on the bare ctx.
    """
    from autobot_shared.ai_lines import ATTACHMENT_TURN_KEY
    from autobot_shared.ssot_config import config
    from chat_workflow import get_chat_workflow_manager
    from chat_workflow.models import LLMIterationContext, build_governed_identity

    session_id = f"delegate-{agent_type}-d{depth}"
    agent_ctx, work_item_id, approval_categories = build_governed_identity({"agent_id": agent_type}, session_id)
    manager = get_chat_workflow_manager()
    ctx = LLMIterationContext(
        **await _subagent_target(manager, config.llm.default_model),
        session_id=session_id,
        terminal_session_id=session_id,
        used_knowledge=False,
        rag_citations=[],
        workflow_messages=[],
        initial_prompt=task,
        message=task,
        agent_context=agent_ctx,
        # #16950: the parent's work item and gates travel with the work. Built from the
        # child profile alone, a parent held from an action could delegate it unheld.
        work_item_id=inherited.work_item_id or work_item_id,
        requires_approval_before=sorted(set(approval_categories) | inherited.authority.approval_gates),
        authority=inherited.authority,
        context={
            "delegation_depth": depth + 1,
            **({ATTACHMENT_TURN_KEY: True} if inherited.approve_every_call else {}),
            # #19957: the child declares what its parent declared, so it holds exactly what the parent holds.
            **_declared_for_child(approval_categories, inherited),
        },
        # #13821: a subagent acts for the same authenticated user, so it inherits
        # their role rather than silently dropping to the default. Leaving it
        # unset would reproduce the pre-#13821 bug (an admin denied the tools
        # they are entitled to) the moment delegation ships. The value comes from
        # the delegating ctx, which a trusted server-side overlay produced — not
        # from anything the caller can set.
        auth_role=auth_role,
    )
    logger.info("delegation: internal subagent agent=%s depth=%d model=%s", agent_type, depth, ctx.selected_model)
    responses: List[str] = []
    # Uses the shared ChatWorkflowManager singleton — safe because the loop keys all
    # state off the per-call ctx (sessions/history never touched). The lone shared
    # instance var it toggles, ``_current_lightweight_mode``, only tags stream-cost
    # metadata (best-effort; GH#11216 tracks moving it onto ctx for full isolation).
    async for item in manager._execute_llm_continuation_loop(ctx):
        # The loop streams WorkflowMessages, then yields a final
        # ``(all_llm_responses, execution_history, error)`` tuple.
        if isinstance(item, tuple) and len(item) == 3:
            responses = item[0] or responses
    return "\n".join(r for r in responses if r)


# Engine registry — provider-agnostic dispatch; new engines register a name here.
_ENGINES: Dict[str, Callable[[str, str, int, str, Inheritance], Awaitable[str]]] = {
    "claude_code": _run_claude_code_subagent,
    "internal": _run_internal_subagent,
}


async def run_delegated_subtask(
    task: str,
    agent_type: str = "research_agent",
    depth: int = 0,
    engine: str = "claude_code",
    parent_agent_id: str | None = None,
    auth_role: str = DEFAULT_AUTH_ROLE,
    parent: Any = None,
) -> str:
    """Run a delegated subtask as a governed subagent (GH#11207).

    #16950: ``parent`` is the delegating run's ctx. The child inherits its full
    authority (gates, boundary, grants) and its work item, met with the child's own,
    so delegating can never widen what the parent may do. None, for a delegation
    with no parent run, inherits nothing.

    #13821: ``auth_role`` is the delegating session's authenticated role, carried
    so a subagent acts with the same RBAC identity as the user who asked for it —
    it is not a privilege grant, since the value can only come from a trusted
    server-side overlay upstream. Defaulting it instead would deny an admin the
    tools they are entitled to, which is the bug #13821 fixes.

    Raises ``ValueError`` past ``MAX_DELEGATION_DEPTH``, for an unknown engine, or
    for an *unbounded* ``agent_type`` (GH#13588), and ``ProviderTurnRefused``,
    before any engine starts, while the provider switch is set or cannot be read
    (#23915). Emits an INFO log with engine, depth, parent_agent_id, and child
    agent_type for observability (GH#11266 validation plan gate).
    """
    from orchestration.agent_registry import is_unbounded_agent_id
    from services.llm_default_route import refuse_delegation_while_switched

    if depth >= MAX_DELEGATION_DEPTH:
        raise ValueError(
            f"max delegation depth {MAX_DELEGATION_DEPTH} reached (depth={depth}); "
            "complete this task directly instead of delegating further"
        )
    # GH#13588: ``agent_type`` reaches here straight from the model's tool call, so a
    # delegating agent could name a designated executor and obtain a subagent with no
    # boundary — an escalation the parent's own manifest cannot express, since
    # ``delegate`` is not itself an infra/shell tool. Unregistered ids are safe (they
    # resolve to the default boundary); an executor id is the case to refuse.
    if is_unbounded_agent_id(agent_type):
        raise ValueError(
            f"delegation to unbounded agent {agent_type!r} is refused: a subagent may not hold "
            "a wider tool boundary than the profiles available to delegation (GH#13588)"
        )
    inherited = Inheritance.of(parent)
    if parent_agent_id is None and getattr(parent, "agent_context", None) is not None:
        parent_agent_id = parent.agent_context.agent_id
    runner = _ENGINES.get(engine)
    if runner is None:
        raise ValueError(f"unknown delegation engine: {engine!r} (available: {sorted(_ENGINES)})")
    await refuse_delegation_while_switched()
    logger.info(
        "[GH#11266] delegation dispatch: parent=%s engine=%s child=%s depth=%d task=%.80r",
        parent_agent_id or "root",
        engine,
        agent_type,
        depth,
        task,
    )
    started = time.monotonic()
    result = await runner(task, agent_type, depth, auth_role, inherited)
    logger.info(
        "[GH#11266] delegation done: child=%s depth=%d elapsed=%.2fs", agent_type, depth, time.monotonic() - started
    )
    return result


def _delegation_choice(params: Dict[str, Any], ctx: Any) -> "tuple[str, str, int]":
    """The call's agent type and engine, and the depth the calling run is at."""
    depth = int(((getattr(ctx, "context", None) or {}) if ctx else {}).get("delegation_depth", 0))
    return params.get("agent_type", "research_agent"), params.get("engine", "claude_code"), depth


#: What the model and the user read of a failed subtask: the exception's own text may name hosts, paths or keys.
DELEGATION_FAILED_TEXT = "Delegation failed: the subtask could not be run. The server log names the failure."


def _failed_delegation(task: str, exc: Exception, execution_results: list):
    """Record a failed subtask; the error message the user sees."""
    from async_chat_workflow import WorkflowMessage

    logger.warning("[GH#11207] Delegation failed: %s", describe_failure(exc))
    execution_results.append({"tool": "delegate", "task": task, "status": "error", "error": DELEGATION_FAILED_TEXT})
    metadata = {"message_type": "delegate_tool", "error": True}
    return WorkflowMessage(type="error", content=DELEGATION_FAILED_TEXT, metadata=metadata)


def _completed_delegation(task: str, agent_type: str, engine: str, result: str, execution_results: list):
    """Record a finished subtask; the message the user sees."""
    from async_chat_workflow import WorkflowMessage

    record = {"tool": "delegate", "task": task, "agent_type": agent_type, "engine": engine}
    execution_results.append({**record, "status": "completed", "result": result})
    return WorkflowMessage(
        type="delegation",
        content=f"Subagent ({agent_type}) completed: {result[:200]}",
        metadata={"message_type": "delegate_tool", "agent_type": agent_type, "engine": engine},
    )


async def run_delegation_call(task: str, params: Dict[str, Any], ctx: Any, execution_results: list):
    """One permitted ``delegate`` tool call: run the subtask, record its result and yield what the user sees.

    A switch refusal is not a failed delegation: it is raised, so the turn says and stores it once (#23730).
    """
    from services.llm_default_route import ProviderTurnRefused

    agent_type, engine, depth = _delegation_choice(params, ctx)
    try:
        result = await run_delegated_subtask(
            task,
            agent_type=agent_type,
            depth=depth,
            engine=engine,
            auth_role=ctx.auth_role if ctx is not None else DEFAULT_AUTH_ROLE,
            parent=ctx,  # #16950: the child inherits the parent's authority
        )
    except ProviderTurnRefused:
        raise
    except Exception as exc:
        yield _failed_delegation(task, exc, execution_results)
        return
    yield _completed_delegation(task, agent_type, engine, result, execution_results)


def _record_only_delegation(params: Dict[str, Any], execution_results: list):
    """Delegation off: record the request without running it (#657)."""
    from async_chat_workflow import WorkflowMessage

    task = params.get("task", "")
    reason = params.get("reason", "Task delegation")
    logger.info("[Issue #657] Delegate tool invoked (record-only): task=%s, reason=%s", task[:100], reason)
    execution_results.append(
        {
            "tool": "delegate",
            "task": task,
            "reason": reason,
            "wait_for_result": params.get("wait_for_result", True),
            "status": "pending_delegation",
        }
    )
    return WorkflowMessage(
        type="delegation",
        content=f"Delegating subtask: {task[:100]}...",
        metadata={"message_type": "delegate_tool", "reason": reason, "task": task},
    )


def _claim_turn_slot(task: str, ctx: Any, execution_results: list):
    """Count this call against the per-turn fan-out limit (GH#11266); the refusal message when it is used up."""
    from async_chat_workflow import WorkflowMessage

    ctx_dict = (getattr(ctx, "context", None) or {}) if ctx else {}
    used: int = ctx_dict.get("delegations_this_turn", 0)
    if used >= MAX_DELEGATIONS_PER_TURN:
        error = f"per-turn delegation limit ({MAX_DELEGATIONS_PER_TURN}) reached"
        logger.warning("[GH#11266] %s", error)
        execution_results.append({"tool": "delegate", "task": task, "status": "error", "error": error})
        return WorkflowMessage(
            type="error",
            content=f"Delegation blocked: {error}",
            metadata={"message_type": "delegate_tool", "error": True},
        )
    if ctx is not None and ctx.context is not None:
        ctx.context["delegations_this_turn"] = used + 1
    return None


async def handle_delegation(params: Dict[str, Any], execution_results: list, ctx: Any):
    """A permitted ``delegate`` call: record only when off, else run it within the per-turn limit."""
    if not DELEGATION_ENABLED:
        yield _record_only_delegation(params, execution_results)
        return
    task = params.get("task", "")
    refusal = _claim_turn_slot(task, ctx, execution_results)
    if refusal is not None:
        yield refusal
        return
    async for msg in run_delegation_call(task, params, ctx, execution_results):
        yield msg
