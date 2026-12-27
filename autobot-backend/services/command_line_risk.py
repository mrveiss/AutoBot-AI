# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How a shell command's risk feeds the AI-line resolver (#19950, #16840).

Three inputs to ``services.ai_line_enforcement.resolve_action_line`` live here so the resolver stays one decision:

* a command that only reads is unmanaged (#19950);
* a command a person already said "approve similar commands in future" to runs unheld for that person (#16840);
* with the permission system on, a command a deny rule matches is line 3, as is every command while the rules
  cannot be read (#17852).

The learned rules are ONE set, shared by the chat tool seam and the agent terminal (``shared_approval_manager``),
and every rule belongs to the user who created it, keyed by the verified user id. A rule can only turn a line-2
hold into a run, and only for a SAFE or MODERATE command: a destructive or unknown-risk command always asks,
and a learned rule never touches line 3.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Mapping, Optional

from autobot_shared.ai_lines import (
    SOURCE_COMMAND_RULE,
    SOURCE_DEFAULT,
    SOURCE_LEARNED_RULE,
    AiLine,
    LineResolution,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.status_enums import CommandRisk
from autobot_shared.tool_catalogue import SHELL_EXEC_TOOLS, canonical_tool_name
from services.command_approval_manager import CommandApprovalManager

logger = get_logger(__name__)

LEARNABLE_RISKS = frozenset({CommandRisk.SAFE, CommandRisk.MODERATE})
_manager: Optional[CommandApprovalManager] = None
_RULES_UNREADABLE = "the permission rules cannot be read, so no command runs"


def shared_approval_manager() -> CommandApprovalManager:
    """The one approval manager, and so the one learned-rule set, for chat and the agent terminal."""
    global _manager
    if _manager is None:
        _manager = CommandApprovalManager()
    return _manager


def reset_shared_approval_manager() -> None:
    """Drop the shared manager and every learned rule in it, so tests that build one do not share state."""
    global _manager
    _manager = None


def _shell_command(tool_name: str, params: Optional[Mapping[str, Any]]) -> Optional[str]:
    command = (params or {}).get("command") if canonical_tool_name(tool_name) in SHELL_EXEC_TOOLS else None
    return command if command and isinstance(command, str) else None


def assess_command_risk(command: str) -> Optional[CommandRisk]:
    """The command's risk, or ``None`` when the classifier cannot answer (callers fail closed)."""
    try:
        from secure_command_executor import SecureCommandExecutor

        return SecureCommandExecutor(use_docker_sandbox=False).assess_command_risk(command)[0]
    except Exception as exc:  # noqa: BLE001 - fail closed on an unreadable verdict
        logger.error("Command risk unreadable (%s); the command keeps its tool's line", exc)
        return None


def is_read_only_call(tool_name: str, params: Optional[Mapping[str, Any]], cwd: Optional[str] = None) -> bool:
    """Whether this call is a shell command rated SAFE that also only reads (#19950).

    The tool name says only "runs a command", so the command decides. SAFE alone is not enough: it covers
    ``git push`` and ``curl -X POST``. No command, or a classifier that cannot answer, is not read-only:
    the call keeps the tool's own line. *cwd* is the session's working directory (#19990), ``None`` when unknown.
    """
    command = _shell_command(tool_name, params)
    if not command or assess_command_risk(command) is not CommandRisk.SAFE:
        return False
    from security.read_only_commands import is_read_only_command as only_reads

    return only_reads(command, cwd)


async def lift_by_learned_rule(
    resolution: LineResolution,
    tool_name: str,
    params: Optional[Mapping[str, Any]],
    user_id: Any,
    *,
    applies: bool = True,
) -> LineResolution:
    """Line 1 for a line-2 shell command that one of *user_id*'s own learned rules matches; else unchanged.

    Lifts only an UNSET line (``SOURCE_DEFAULT``): an approval-baseline hold ("never autonomous"), a role hold (a
    role policy only tightens) and an explicitly stored line 2 stay held. The rule belongs to the approver who
    created it; it is in process memory, and persistence across workers and restarts is #22314.
    """
    command = _shell_command(tool_name, params)
    if not (applies and user_id and command) or resolution.source != SOURCE_DEFAULT:
        return resolution
    risk = assess_command_risk(command)
    if risk not in LEARNABLE_RISKS:
        return resolution
    if not await shared_approval_manager().check_auto_approve_rules(str(user_id), command, risk.value):
        return resolution
    logger.info("Command auto-approved by a learned rule: %s (user: %s, risk: %s)", command, user_id, risk.value)
    return dataclasses.replace(resolution, line=AiLine.AUTONOMOUS, source=SOURCE_LEARNED_RULE)


def rule_refusal(command: Optional[str]) -> Optional[str]:
    """Why the permission rules refuse *command*, naming the rule by its description; else ``None`` (#17852).

    Only deny rules refuse; ask and allow rules are not read here. ``None`` with the permission system off.
    """
    if not command or not config.permission.enabled:
        return None
    try:
        from services.permission_matcher import MatchResult, get_permission_matcher

        matcher = get_permission_matcher()
        result, rule = matcher.match("Bash", command)
    except Exception as exc:  # noqa: BLE001 - fail closed: rules that cannot be applied refuse
        logger.error("Permission rules could not be applied (%s); the command is refused", type(exc).__name__)
        return _RULES_UNREADABLE
    if result is MatchResult.DENY:
        return f"the deny rule '{rule.description}' refuses it" if rule.description else "a deny rule refuses it"
    return _RULES_UNREADABLE if matcher.unavailable_reason else None


def rule_refusal_message(reason: str) -> str:
    """What the person or the model is told; it never repeats the command."""
    return f"This command was not run: {reason}"


def refuse_by_rule(resolution: LineResolution, tool_name: str, params: Optional[Mapping[str, Any]]) -> LineResolution:
    """Line 3 for a shell command the permission rules refuse, over any stored or learned line; else unchanged."""
    if resolution.line is AiLine.NEVER:
        return resolution
    reason = rule_refusal(_shell_command(tool_name, params))
    if not reason:
        return resolution
    return dataclasses.replace(resolution, line=AiLine.NEVER, source=SOURCE_COMMAND_RULE, refused_by=reason)
