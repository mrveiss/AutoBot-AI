# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Permission Matcher - Claude Code Style Permission System

Provides glob-pattern matching for commands with precedence handling.
Supports Allow/Ask/Deny rules with wildcard patterns.

Precedence: DENY > ASK > ALLOW > DEFAULT (risk-based)

DENY and ASK rules are tried against the line and against each command it runs, as
parsed (``security.command_forms``, ``security.rule_patterns``). A line that cannot
be read is ASK. An ALLOW rule only covers a line holding a single command. With no
readable base ruleset every line is ASK (#17852, #23920).

``AUTOBOT_PERMISSION_RULES_FILE`` adds rules to the base ruleset; it never replaces
it, so it cannot take a base deny or ask away. Neither can ``remove_rule`` (#23919).

Known limits of reading a line (the risk check still applies to all of them):
    - what ``xargs`` runs is not read as a command;
    - a ``case`` label inside a group or substitution can hide its arm;
    - ``$((cmd) 2>&1)`` and nested backticks are not read;
    - ``curl u | xargs grep python`` is refused although nothing runs the download;
    - ``<<`` in arithmetic reads as a here-document, and ``$VAR/...`` as a command name asks;
    - a very long line is slow to read;
    - ``cd / && rm -rf *`` is stopped by the risk check, not by a rule.

Usage:
    from services.permission_matcher import PermissionMatcher, MatchResult

    matcher = PermissionMatcher()
    result, rule = matcher.match("Bash", "ls -la")

    if result == MatchResult.ALLOW:
        # Auto-approve the command
        pass
    elif result == MatchResult.ASK:
        # Request user approval
        pass
    elif result == MatchResult.DENY:
        # Block the command
        pass
    elif result == MatchResult.DEFAULT:
        # Fall back to risk-based assessment
        pass
"""

import fnmatch
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root
from autobot_shared.ssot_config import PermissionAction, PermissionMode, config
from security.command_forms import ParsedLine, parse_shell_line
from security.command_segments import command_segments
from security.permission_ruleset import RulesetUnavailable, base_ruleset_path, read_rules
from security.rule_patterns import pattern_names_a_command, removes_paths, unreadable_target

logger = get_logger(__name__)


class MatchResult(Enum):
    """Result of permission rule matching."""

    ALLOW = PermissionAction.ALLOW.value  # Auto-approve without prompting (#19730)
    ASK = PermissionAction.ASK.value  # Always prompt for approval
    DENY = PermissionAction.DENY.value  # Block completely
    DEFAULT = "default"  # Fall back to risk-based assessment


@dataclass
class PermissionRule:
    """A single permission rule."""

    tool: str
    pattern: str
    action: PermissionAction
    description: str = ""
    #: A deny or ask rule of the base ruleset: nothing loaded or added later removes it.
    protected: bool = False

    def matches(self, tool: str, command: str) -> bool:
        """
        Check if this rule matches the given tool and command.

        Uses fnmatch for glob-style pattern matching.
        Patterns support:
        - "*" matches any characters
        - "?" matches single character

        Args:
            tool: Tool name (e.g., "Bash", "Read", "Write")
            command: Full command string

        Returns:
            True if rule matches
        """
        # Tool must match exactly (case-insensitive)
        if self.tool.lower() != tool.lower():
            return False

        # Pattern matching using fnmatch (glob-style)
        return fnmatch.fnmatch(command, self.pattern)


@dataclass
class _Line:
    """A command line as the deny and ask rules see it (#17852, #23920)."""

    forms: List[str]
    parsed: ParsedLine

    @classmethod
    def read(cls, tool: str, command: str) -> "_Line":
        texts = [command, *command_segments(command)]
        forms = list(dict.fromkeys([*texts, *(" ".join(text.split()) for text in texts)]))
        parsed = parse_shell_line(command) if tool.lower() == "bash" else ParsedLine()
        if unreadable_target(parsed):
            parsed.readable = False
        return cls(forms, parsed)

    def named_by(self, rule: PermissionRule, tool: str) -> bool:
        if rule.tool.lower() != tool.lower():
            return False
        # An ``rm`` rule is about targets, which only the parsed command shows: its text alone
        # would refuse ``rm -rf /tmp/build`` under the root rule.
        as_text = not (removes_paths(rule.pattern) and (self.parsed.readable or self.parsed.nul))
        if as_text and any(rule.matches(tool, form) for form in self.forms):
            return True
        return pattern_names_a_command(rule.pattern, self.parsed)


def _first_match(rules: List[PermissionRule], tool: str, line: _Line) -> PermissionRule | None:
    return next((rule for rule in rules if line.named_by(rule, tool)), None)


class PermissionMatcher:
    """
    Glob-pattern matching for commands with precedence handling.

    Claude Code-style permission system that matches commands against
    allow/ask/deny rules with proper precedence.

    Precedence order: DENY > ASK > ALLOW > DEFAULT

    Attributes:
        allow_rules: List of rules that auto-approve commands
        ask_rules: List of rules that require user approval
        deny_rules: List of rules that block commands
        mode: Current permission mode (affects behavior)
        is_admin: Whether current user has admin privileges
    """

    def __init__(
        self,
        rules_file: str | None = None,
        mode: PermissionMode | None = None,
        is_admin: bool = False,
    ) -> None:
        """
        Initialize permission matcher with rules.

        Args:
            rules_file: Read exactly this ruleset. If not provided, the base
                       ruleset, then config.permission.rules_file on top of it
            mode: Permission mode to use. If not provided, uses config.permission.mode
            is_admin: Whether current user has admin privileges
        """
        self.allow_rules: List[PermissionRule] = []
        self.ask_rules: List[PermissionRule] = []
        self.deny_rules: List[PermissionRule] = []

        # Set mode from config or parameter
        self.mode = mode or config.permission.mode
        self.is_admin = is_admin

        # Load rules from file
        self.unavailable_reason: str | None = None
        self.rules_path = Path(rules_file) if rules_file else base_ruleset_path()
        self._load_rules(self.rules_path, base=True)
        if not rules_file and config.permission.rules_file:
            # A relative configured path is relative to the project root.
            self._load_rules(project_root() / config.permission.rules_file, base=False)

        logger.info(
            f"PermissionMatcher initialized: mode={self.mode.value}, "
            f"is_admin={is_admin}, rules loaded: "
            f"allow={len(self.allow_rules)}, ask={len(self.ask_rules)}, "
            f"deny={len(self.deny_rules)}"
        )

    def _load_rules(self, rules_path: Path, base: bool) -> None:
        """
        Load permission rules from YAML file.

        Args:
            rules_path: The ruleset file. If it cannot be used, every line is ASK.
            base: Whether these are the base rules, whose denies and asks cannot be removed
        """
        try:
            entries = read_rules(rules_path)
        except RulesetUnavailable as e:
            self.unavailable_reason = str(e)
            logger.error("Permission rules unavailable, every command needs approval: %s", e)
            return

        for action, rules in (
            (PermissionAction.ALLOW, self.allow_rules),
            (PermissionAction.ASK, self.ask_rules),
            (PermissionAction.DENY, self.deny_rules),
        ):
            rules.extend(
                PermissionRule(
                    tool=entry.get("tool", "Bash"),
                    pattern=entry["pattern"],
                    action=action,
                    description=entry.get("description", ""),
                    protected=base and action != PermissionAction.ALLOW,
                )
                for entry in entries[action.value]
            )

    def match(self, tool: str, command: str) -> Tuple[MatchResult, PermissionRule | None]:
        """
        Match a command against permission rules.

        Applies precedence: DENY > ASK > ALLOW > DEFAULT

        Args:
            tool: Tool name (e.g., "Bash", "Read", "Write")
            command: Full command string

        Returns:
            Tuple of (MatchResult, matched_rule or None)

        Example:
            result, rule = matcher.match("Bash", "ls -la")
            if result == MatchResult.ALLOW:
                logger.info(f"Auto-approved by rule: {rule.description}")
        """
        line = _Line.read(tool, command)

        # Unknown base rules: no mode or allow rule may approve anything (#17852)
        if self.unavailable_reason is None:
            mode_result = self._check_mode_override(tool, line)
            if mode_result is not None:
                return mode_result, None

        # Precedence: DENY > ASK > ALLOW > DEFAULT
        if rule := _first_match(self.deny_rules, tool, line):
            logger.debug(f"DENY rule matched: {rule.pattern}")
            return MatchResult.DENY, rule

        if self.unavailable_reason is not None:
            description = f"Permission rules unavailable: {self.unavailable_reason}"
            return MatchResult.ASK, PermissionRule(tool, "*", PermissionAction.ASK, description)

        if not line.parsed.readable:
            description = "The command cannot be read, so a person has to look at it"
            return MatchResult.ASK, PermissionRule(tool, "*", PermissionAction.ASK, description)

        if rule := _first_match(self.ask_rules, tool, line):
            logger.debug(f"ASK rule matched: {rule.pattern}")
            return MatchResult.ASK, rule

        # An allow rule names one command; it must not carry a second one through.
        single = len(command_segments(command)) <= 1
        if single and (rule := next((r for r in self.allow_rules if r.matches(tool, command)), None)):
            logger.debug(f"ALLOW rule matched: {rule.pattern}")
            return MatchResult.ALLOW, rule

        # No rule matched - use DEFAULT (risk-based)
        logger.debug(f"No rule matched for {tool}: {command[:50]}...")
        return MatchResult.DEFAULT, None

    def _check_mode_override(self, tool: str, line: _Line) -> MatchResult | None:
        """
        Check if permission mode overrides normal rule matching.

        Args:
            tool: Tool name
            line: The command as the deny rules see it

        Returns:
            MatchResult if mode override applies, None otherwise
        """
        # Admin-only modes require admin privileges
        if config.permission.is_admin_only_mode(self.mode) and not self.is_admin:
            logger.warning(f"Non-admin user attempted to use admin-only mode: {self.mode.value}")
            # Fall through to normal rule matching
            return None

        # Mode-specific behavior
        if self.mode == PermissionMode.BYPASS:
            # bypassPermissions: Skip all permission checks (ADMIN ONLY)
            if self.is_admin:
                logger.debug("BYPASS mode: Auto-allowing all commands (admin)")
                return MatchResult.ALLOW
            # Non-admin can't use bypass mode
            return None

        if self.mode == PermissionMode.DONT_ASK:
            # dontAsk: Auto-approve everything except DENY rules (ADMIN ONLY)
            if self.is_admin:
                # Still check deny rules
                if rule := _first_match(self.deny_rules, tool, line):
                    logger.debug(f"DONT_ASK mode: DENY rule still applies: {rule.pattern}")
                    return MatchResult.DENY
                logger.debug("DONT_ASK mode: Auto-allowing (admin, no deny rule)")
                return MatchResult.ALLOW
            return None

        if self.mode == PermissionMode.PLAN:
            # plan: All write operations require approval
            # This is a hint to the system, not enforced here
            # Write tools should check this mode and require approval
            return None

        if self.mode == PermissionMode.ACCEPT_EDITS:
            # acceptEdits: Accept file edits without approval
            # This affects Write/Edit tools, handled by those tools
            return None

        # DEFAULT mode - use normal rule matching
        return None

    def add_rule(
        self,
        tool: str,
        pattern: str,
        action: PermissionAction,
        description: str = "",
    ) -> bool:
        """
        Add a new permission rule dynamically.

        Args:
            tool: Tool name to match
            pattern: Glob pattern to match command
            action: Permission action (allow/ask/deny)
            description: Human-readable description

        Returns:
            True if rule was added successfully

        Note:
            Adding ALLOW rules for dangerous patterns requires admin privileges.
        """
        # Security check: Only admins can add ALLOW rules
        if action == PermissionAction.ALLOW and not self.is_admin:
            logger.warning("Non-admin attempted to add ALLOW rule")
            return False

        rule = PermissionRule(
            tool=tool,
            pattern=pattern,
            action=action,
            description=description,
        )

        if action == PermissionAction.ALLOW:
            self.allow_rules.append(rule)
        elif action == PermissionAction.ASK:
            self.ask_rules.append(rule)
        elif action == PermissionAction.DENY:
            self.deny_rules.append(rule)

        logger.info(f"Added {action.value} rule: {tool}({pattern})")
        return True

    def remove_rule(self, tool: str, pattern: str) -> bool:
        """
        Remove a permission rule by tool and pattern.

        Args:
            tool: Tool name
            pattern: Glob pattern

        Returns:
            True if rule was found and removed. A base deny or ask rule is never removed.
        """
        for rule_list in [self.allow_rules, self.ask_rules, self.deny_rules]:
            for rule in rule_list[:]:  # Iterate over copy
                if not rule.protected and rule.tool.lower() == tool.lower() and rule.pattern == pattern:
                    rule_list.remove(rule)
                    logger.info(f"Removed {rule.action.value} rule: {tool}({pattern})")
                    return True

        return False

    def get_all_rules(self) -> Dict[str, List[Dict]]:
        """
        Get all rules organized by action.

        Returns:
            Dictionary with 'allow', 'ask', 'deny' keys containing rule lists
        """
        return {
            "allow": [
                {
                    "tool": r.tool,
                    "pattern": r.pattern,
                    "description": r.description,
                }
                for r in self.allow_rules
            ],
            "ask": [
                {
                    "tool": r.tool,
                    "pattern": r.pattern,
                    "description": r.description,
                }
                for r in self.ask_rules
            ],
            "deny": [
                {
                    "tool": r.tool,
                    "pattern": r.pattern,
                    "description": r.description,
                }
                for r in self.deny_rules
            ],
        }

    def set_mode(self, mode: PermissionMode) -> bool:
        """
        Set the permission mode.

        Args:
            mode: New permission mode

        Returns:
            True if mode was set, False if not permitted (non-admin + admin mode)
        """
        # Check if user can use this mode
        if config.permission.is_admin_only_mode(mode) and not self.is_admin:
            logger.warning(f"Non-admin user cannot set admin-only mode: {mode.value}")
            return False

        self.mode = mode
        logger.info(f"Permission mode set to: {mode.value}")
        return True

    def get_mode(self) -> PermissionMode:
        """Get current permission mode."""
        return self.mode

    def get_allowed_modes(self) -> List[PermissionMode]:
        """Get list of modes allowed for current user role."""
        return config.permission.get_allowed_modes_for_role(self.is_admin)


# Singleton instance for easy access
_matcher_instance: PermissionMatcher | None = None


def get_permission_matcher(is_admin: bool = False, reload: bool = False) -> PermissionMatcher:
    """
    Get or create the global permission matcher instance.

    Args:
        is_admin: Whether current user has admin privileges
        reload: Force reload of rules from file

    Returns:
        PermissionMatcher instance
    """
    global _matcher_instance

    if _matcher_instance is None or reload:
        _matcher_instance = PermissionMatcher(is_admin=is_admin)

    # Update admin status if changed
    if _matcher_instance.is_admin != is_admin:
        _matcher_instance.is_admin = is_admin

    return _matcher_instance
