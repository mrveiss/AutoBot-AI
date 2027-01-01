# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""THE enforcement point for the three AI lines (#18430, folds #17463).

Owner rule 2026-10-12: for every ACTION of every tool, AI has one of three lines --
autonomous (run, then report), AI drafts and a person sends (held until the surface's own prompt), or AI never
touches. An unset line counts as line 2. Agents never change a line.

Every surface where an agent acts resolves its line HERE, and only here:

* the chat tool seam      -- ``chat_workflow.tool_dispatch_guards.enforce_ai_line``
* the agent terminal      -- ``services.agent_terminal.service.AgentTerminalService.execute_command``

and nothing else decides whether an agent may act without a person. The pieces that used to
decide on their own are INPUTS here, and can only tighten:

* the approval baseline (#18294) -- a category in the baseline can never be line 1, except that a
  shell command which only reads never gets a baseline category (#19950);
* the role policy ``CommandApprovalManager.needs_approval`` (#17463) -- a role that needs
  approval for a risk can never be line 1;
* the work item's declared ``requires_approval_before`` -- the same floor, add-only.

Failure fails closed: an unreadable line store refuses, an unreadable baseline gates every
category, and a held action is never run on its own.

``repo_tests/ai_line_single_policy_18430_test.py`` fails if a second approval decision appears.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Mapping, Optional

from autobot_shared.ai_lines import (
    CONVERSATION_TOOLS,
    SCOPE_USER,
    SOURCE_COMMAND_RULE,
    VERIFIED_COMPANY_KEY,
    VERIFIED_USER_KEY,
    AiLine,
    LineResolution,
    LineScope,
    action_key,
    declared_categories_of,
    is_mutating,
    resolve_line,
    resolve_scope,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.tool_catalogue import (
    ALWAYS_AVAILABLE_TOOLS,
    approval_category_for,
    canonical_tool_name,
    valid_approval_categories,
)
from module_connections import COMPANY_AI_LINE, connections
from services.audit_logger import audit_log
from services.command_line_risk import is_read_only_call as _is_read_only_command
from services.command_line_risk import lift_by_learned_rule, refuse_by_rule, rule_refusal_message
from user_management.database import get_async_session_factory

logger = get_logger(__name__)

ENFORCEMENT_REQUESTER_PREFIX = "ai-line"

#: The tool name a shell command carries in the tool-effect catalogue.
TERMINAL_TOOL = "execute_command"


class Outcome(str, Enum):
    RUN = "run"
    HOLD = "hold"
    REFUSE = "refuse"


@dataclass(frozen=True)
class LineVerdict:
    """What the enforcement point decided for one action."""

    outcome: Outcome
    resolution: LineResolution

    @property
    def message(self) -> str:
        key, why = self.resolution.key, self.resolution.reason
        if self.outcome is Outcome.RUN:
            return f"'{key}' ran on line 1 (autonomous) and was reported"
        if self.outcome is Outcome.REFUSE and self.resolution.source == SOURCE_COMMAND_RULE:
            return rule_refusal_message(why)
        if self.outcome is Outcome.REFUSE:
            return f"'{key}' is refused: AI never touches this action ({why})"
        if key.split(":", 1)[0] == TERMINAL_TOOL:
            return f"This command was not run: it needs your approval first ({why})"
        return f"Action '{key}' requires approval before proceeding: AI drafts, a person sends ({why})"


async def gated_categories(declared: Iterable[str]) -> list[str]:
    """Baseline categories plus the declared ones. An unreadable baseline gates EVERY category."""
    try:
        from chat_workflow.approval_baseline import baseline_approval_categories

        baseline = await baseline_approval_categories()
    except Exception as exc:  # noqa: BLE001 - fail closed on any read failure
        logger.error("Approval baseline unreadable (%s); every category stays gated", exc)
        baseline = sorted(valid_approval_categories())
    return sorted(set(baseline) | {c for c in declared if isinstance(c, str)})


async def _stored(scope: Optional[LineScope], key: str) -> tuple[Optional[AiLine], bool]:
    """``(stored line, store unavailable)``. No scope means nothing to read a line from: unset.

    A personal line is unset too when no installed module stores lines at all (#23842), so reads run and a
    mutating call is held for a person. A company's line, or a store that is declared but unloadable, is
    unavailable and refuses.
    """
    if scope is None or (scope.kind == SCOPE_USER and not connections.declared(COMPANY_AI_LINE)):
        return None, False
    try:
        stored_line = connections.require(COMPANY_AI_LINE)  # none: the store is unavailable (#23842)
        async with get_async_session_factory()() as session:
            return await stored_line(session, scope.id, key, scope.kind), False
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.error("AI line store unreadable for %s (%s); failing closed", key, exc)
        return None, True


async def resolve_action_line(
    tool_name: str,
    params: Optional[Mapping[str, Any]],
    company_id: Any,
    *,
    user_id: Any = None,
    declared_categories: Iterable[str] = (),
    role_requires_approval: bool = False,
    learned_rules_apply: bool = True,
) -> LineResolution:
    """Resolve the effective line for one action. Read-only: creates nothing, runs nothing.

    LineScope: the verified company; with none, the verified user's personal scope (#18430). A shell command that
    only reads gets no baseline category, so the baseline floor does not apply to it, and counts as not mutating
    (#19950); a work item's declared category still does. A company that is
    present but malformed is not a missing one and is never replaced by the user's scope.
    """
    key = action_key(tool_name, params)
    scope = resolve_scope(company_id, user_id)
    stored, unavailable = await _stored(scope, key)
    read_only = _is_read_only_command(tool_name, params)
    # A work item's own declared gate still applies to a read or to an always-available tool (#17237); the baseline's
    # floor cannot.
    unmanaged = read_only or canonical_tool_name(tool_name) in ALWAYS_AVAILABLE_TOOLS
    gated = list(declared_categories) if unmanaged else await gated_categories(declared_categories)
    category = approval_category_for(tool_name, gated)
    resolution = resolve_line(
        key,
        stored=stored,
        mutating=not read_only and is_mutating(tool_name),
        baseline_category=category,
        role_requires_approval=role_requires_approval,
        store_unavailable=unavailable,
        scope_missing=scope is None,
    )
    resolution = await lift_by_learned_rule(resolution, tool_name, params, user_id, applies=learned_rules_apply)
    return refuse_by_rule(resolution, tool_name, params)  # last, so nothing above lifts a refusal (#17852)


def turn_requires_approval(tool_name: str, ctx: Any) -> bool:
    """Whether the turn itself puts *tool_name* behind a person's approval (#20195).

    A turn that carries attached files holds untrusted text in its prompt, so every tool call of it needs a
    yes, reads included. The two conversation tools stay free: gating them would stall the answer itself. This
    is the existing ``role_requires_approval`` floor of ``resolve_line`` (a stored ``never`` still refuses).
    """
    return bool(getattr(ctx, "approve_every_call", False)) and tool_name not in CONVERSATION_TOOLS


async def call_needs_approval(tool_call: Mapping[str, Any], ctx: Any) -> bool:
    """Plan-time projection for the chat graph's interrupt: line 2 (GH#11202).

    Asks the same resolver ``enforce_line`` applies, so the interrupt and the dispatch seam cannot disagree.
    Line 3 gets no card: no yes lifts it. The dispatch seam refuses it and the model is told (#19957).
    """
    params = tool_call.get("params") or tool_call.get("arguments") or {}
    resolution = await resolve_action_line(
        tool_call.get("name", ""),
        params if isinstance(params, dict) else {},
        (getattr(ctx, "context", None) or {}).get(VERIFIED_COMPANY_KEY),
        user_id=(getattr(ctx, "context", None) or {}).get(VERIFIED_USER_KEY),
        declared_categories=declared_categories_of(ctx),
        role_requires_approval=turn_requires_approval(tool_call.get("name", ""), ctx),
        learned_rules_apply=not turn_requires_approval(tool_call.get("name", ""), ctx),
    )
    return resolution.line is AiLine.DRAFT_THEN_SEND


def _fingerprint_key() -> bytes:
    """HMAC key derived from the platform session-signing secret, the way the auth middleware resolves it.

    ``ssot_config.jwt_secret``, else ``ssot_config.secret_key`` (``auth_middleware._get_jwt_secret``); the digest
    is domain-separated so the signing secret itself is never the HMAC key. With neither set it is random for
    this process: a fingerprint then cannot be matched after a restart, so an approval bound to it has to be
    given again, which is the safe direction. That choice is logged once, naming the setting and never a value.
    """
    secret = ssot_config.jwt_secret or ssot_config.secret_key
    if secret:
        return hashlib.sha256(b"ai-line-fingerprint:" + secret.encode()).digest()
    _warn_random_key_once()
    return _PROCESS_KEY


def fingerprint_key_is_configured() -> bool:
    """Whether the fingerprint key comes from a configured secret, not the per-process random fallback (#23347).

    A fingerprint made with the random key cannot be matched by another worker or after a restart.
    """
    return bool(ssot_config.jwt_secret or ssot_config.secret_key)


def _warn_random_key_once() -> None:
    log_once(
        logger,
        logging.ERROR,
        "random_process_key",
        "AUTOBOT_JWT_SECRET (and SECRET_KEY) are unset: AI-line approvals are bound with a random per-process key "
        "and must be given again after a restart",
    )


_PROCESS_KEY = secrets.token_bytes(32)


def shown_call_fingerprint(tool_name: str, params: Optional[Mapping[str, Any]]) -> str:
    """HMAC of the RAW call (tool + params), so a person's yes is bound to exactly what they were shown.

    Raw, not redacted: two calls that differ only in a masked credential are different calls (#18430). The
    digest does not reveal the params.
    """
    body = json.dumps({"k": action_key(tool_name, params), "p": dict(params or {})}, sort_keys=True, default=str)
    return hmac.new(_fingerprint_key(), body.encode("utf-8"), hashlib.sha256).hexdigest()


async def _report(
    verdict: LineVerdict,
    requested_by: str,
    surface: str,
    floor_waived: bool = False,
    user_id: Any = None,
    company_id: Any = None,
    agent_id: Optional[str] = None,
) -> None:
    """Line 1 'then report', and the trail for refusals and holds. Best effort; never blocks the action.

    The actor is the verified user when known, else the internal ``ai-line:<session>`` scope (one per session, so
    threat detection's per-user volume rule never pools unrelated sessions into a single bucket); the requester (a chat
    session id) is the audit event's ``session_id`` and never stands in for a user (#18844).

    ``company_id`` and ``agent_id`` (ids only, when the surface has them) name the agent for threat detection's
    ``pause_agent`` response (#21853); without both it only alerts.
    """
    try:
        await audit_log(
            f"ai_line.{verdict.outcome.value}",
            result="success",
            user_id=(
                str(user_id) if user_id else f"{ENFORCEMENT_REQUESTER_PREFIX}:{requested_by}"
            ),  # one bucket per session (#18844)
            session_id=requested_by,
            resource=verdict.resolution.key,
            details={
                "surface": surface,
                "source": verdict.resolution.source,
                **({"attachment_floor_waived": True} if floor_waived else {}),  # #20195: ran on the admin's setting
                **({"company_id": str(company_id)} if company_id else {}),  # #21853
                **({"agent_id": str(agent_id)} if agent_id else {}),
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI line report for %s was not recorded: %s", verdict.resolution.key, exc)


async def enforce_line(
    *,
    tool_name: str,
    params: Optional[Mapping[str, Any]],
    company_id: Any,
    requested_by: str,
    surface: str,
    user_id: Any = None,
    declared_categories: Iterable[str] = (),
    role_requires_approval: bool = False,
    learned_rules_apply: bool = True,
    approved_fingerprints: frozenset[str] = frozenset(),
    floor_waived: bool = False,
    agent_id: Optional[str] = None,
) -> LineVerdict:
    """Decide and apply the line for one agent action: line 1 RUN (reported), 2 HOLD, 3 REFUSE.

    ``floor_waived``: the admin setting lifted the attachment floor for this call (#20195); the report says so.
    ``agent_id``: ONLY a platform-assigned company agent id (an ``agent_org_nodes.agent_id`` the platform itself
    resolved, e.g. a heartbeat/dispatch run); never a caller-supplied string such as a create-session body field, or
    a caller could name another agent and flood to get it paused. The report carries it for threat detection's
    ``pause_agent`` (#21853). No surface passes one today, so that response stays alert-only (#21869).

    A HOLD is a verdict, never a queue row: nothing resumes a row filed here, so the surface that asked holds the
    action in its own live prompt (the chat card, the terminal queue, the voice "not run") (#23119).
    ``approved_fingerprints`` are the calls a person was SHOWN and said yes to in the surface's own interrupt: a
    call whose :func:`shown_call_fingerprint` is in the set satisfies line 2; nothing satisfies line 3.
    """
    resolution = await resolve_action_line(
        tool_name,
        params,
        company_id,
        user_id=user_id,
        declared_categories=declared_categories,
        role_requires_approval=role_requires_approval,
        learned_rules_apply=learned_rules_apply,
    )
    if resolution.line is AiLine.NEVER:
        verdict = LineVerdict(Outcome.REFUSE, resolution)
    elif resolution.line is AiLine.AUTONOMOUS or shown_call_fingerprint(tool_name, params) in approved_fingerprints:
        verdict = LineVerdict(Outcome.RUN, resolution)
    else:
        verdict = LineVerdict(Outcome.HOLD, resolution)
    await _report(verdict, requested_by, surface, floor_waived, user_id, company_id, agent_id)
    return verdict
