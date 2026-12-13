# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Centralized Command Security Patterns for AutoBot
==================================================

Single Source of Truth for dangerous command detection and safe command lists.

Issue #765: Consolidates duplicate patterns from:
- src/agents/system_command_agent.py
- src/agents/overseer/step_executor_agent.py
- src/secure_command_executor.py

Usage:
    from security.command_patterns import (
        is_dangerous_command,
        is_safe_command,
        check_dangerous_patterns,
        DANGEROUS_PATTERNS,
        SAFE_COMMANDS,
    )

    # Check if command is dangerous
    is_dangerous, reason = is_dangerous_command("rm -rf /")

    # Check if base command is safe
    if is_safe_command("ls"):
        ...
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import FrozenSet, List, Tuple

from security.network_tool_commands import HTTP_SERVER_RE, NETWORK_TOOL_COMMANDS
from utils.encoding_utils import strip_ansi_codes

# =============================================================================
# DANGEROUS COMMAND PATTERNS - STRING-BASED (Simple Matching)
# =============================================================================
# Used for quick substring checks. These are the patterns from system_command_agent.py

DANGEROUS_SUBSTRINGS: FrozenSet[str] = frozenset(
    {
        "rm -rf /",
        "rm -rf /*",
        "dd if=/dev/zero",
        "mkfs",
        "format",
        "> /dev/sda",
        "fork bomb",
        ":(){ :|:& };:",
        "chmod -R 777 /",
        "chown -R",
        "shutdown",
        "reboot",
        "init 0",
        "systemctl poweroff",
    }
)


# =============================================================================
# DANGEROUS COMMAND PATTERNS - REGEX-BASED (Precise Matching)
# =============================================================================
# Compiled regex patterns with descriptions for detailed security checking.
# Consolidated from step_executor_agent.py and secure_command_executor.py


@dataclass(frozen=True)
class DangerousPattern:
    """A dangerous command pattern with its regex and description."""

    pattern: re.Pattern
    description: str
    severity: str = "high"  # "high", "critical", "forbidden"


# Issue #765: Unified regex patterns from all sources
DANGEROUS_REGEX_PATTERNS: Tuple[DangerousPattern, ...] = (
    # Recursive delete patterns
    DangerousPattern(
        re.compile(r"\brm\s+(-[rf]+\s+)*(/|~|\$HOME)", re.IGNORECASE),
        "Recursive delete on root/home",
        "critical",
    ),
    DangerousPattern(
        re.compile(r"\brm\s+-rf\s+\*", re.IGNORECASE),
        "Recursive delete all files",
        "critical",
    ),
    DangerousPattern(
        re.compile(r"rm\s+-rf\s+/", re.IGNORECASE),
        "rm -rf / pattern",
        "forbidden",
    ),
    DangerousPattern(HTTP_SERVER_RE, "Local HTTP file server (python -m http.server)", "high"),  # #22845
    # Fork bomb
    DangerousPattern(
        re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|"),
        "Fork bomb pattern",
        "forbidden",
    ),
    DangerousPattern(
        re.compile(r":\(\)\{\s*:\|:&\s*\};:"),
        "Fork bomb variant",
        "forbidden",
    ),
    # Filesystem operations
    DangerousPattern(
        re.compile(r"\bmkfs\b", re.IGNORECASE),
        "Filesystem format",
        "critical",
    ),
    DangerousPattern(
        re.compile(r"\bdd\s+.*of=/dev/", re.IGNORECASE),
        "Direct disk write with dd",
        "critical",
    ),
    DangerousPattern(
        re.compile(r">\s*/dev/sd[a-z]", re.IGNORECASE),
        "Write to disk device",
        "critical",
    ),
    # Permission changes
    DangerousPattern(
        re.compile(r"\bchmod\s+-R\s+777\s+/", re.IGNORECASE),
        "Recursive chmod 777 on root",
        "critical",
    ),
    DangerousPattern(
        re.compile(r"\bchown\s+-R\s+.*\s+/\s*$", re.IGNORECASE),
        "Recursive chown on root",
        "critical",
    ),
    # System control
    DangerousPattern(
        re.compile(r"\bshutdown\b|\breboot\b|\bpoweroff\b", re.IGNORECASE),
        "System shutdown/reboot",
        "high",
    ),
    DangerousPattern(
        re.compile(r"\bsystemctl\s+(stop|disable)\s+", re.IGNORECASE),
        "Stop/disable system service",
        "high",
    ),
    # Process control
    DangerousPattern(
        re.compile(r"\bkill\s+-9\s+-1\b", re.IGNORECASE),
        "Kill all processes",
        "critical",
    ),
    # Network/Firewall
    DangerousPattern(
        re.compile(r"\biptables\s+-F\b", re.IGNORECASE),
        "Flush firewall rules",
        "high",
    ),
    # Sensitive file access
    DangerousPattern(
        re.compile(r"/etc/passwd", re.IGNORECASE),
        "Password file access",
        "high",
    ),
    DangerousPattern(
        re.compile(r"/etc/shadow", re.IGNORECASE),
        "Shadow file access",
        "critical",
    ),
    # Command injection patterns
    DangerousPattern(
        re.compile(r"[$<>]\(.*\)"),
        "Command substitution ($(), or process substitution <() >(), #19462)",
        "high",
    ),
    DangerousPattern(
        re.compile(r"`.*`"),
        "Backtick command substitution",
        "high",
    ),
    # Chained dangerous commands
    DangerousPattern(
        re.compile(r";\s*rm\s+-r", re.IGNORECASE),
        "Command chaining with rm",
        "critical",
    ),
    DangerousPattern(
        re.compile(r"&&\s*rm\s+-r", re.IGNORECASE),
        "Conditional rm",
        "critical",
    ),
    DangerousPattern(
        re.compile(r"\|\s*rm\s+-r", re.IGNORECASE),
        "Piped to rm",
        "critical",
    ),
)


# =============================================================================
# SAFE COMMAND LISTS
# =============================================================================
# Commands that are generally safe to execute without special approval.

SAFE_COMMANDS: FrozenSet[str] = frozenset(
    {
        # Basic filesystem inspection
        "ls",
        "pwd",
        "whoami",
        "hostname",
        "date",
        "uptime",
        "uname",
        "cat",
        "head",
        "tail",
        "less",
        "more",
        "wc",
        "sort",
        "uniq",
        "file",
        "stat",
        "which",
        "whereis",
        "type",
        "tree",
        # Text processing (read-only)
        "grep",
        "awk",
        "sed",
        "cut",
        "tr",
        "find",
        "locate",
        # System monitoring
        "df",
        "du",
        "free",
        "top",
        "htop",
        "ps",
        "pgrep",
        # Network diagnostics
        "ip",
        "ifconfig",
        "netstat",
        "ss",
        "ping",
        "traceroute",
        "dig",
        "nslookup",
        "host",
        "arp",
        "route",
        # Output and environment
        "echo",
        "printf",
        "env",
        "printenv",
        # User info
        "id",
        "groups",
        "w",
        "who",
        "last",
        # Development tools
        "git",
        "npm",
        "python",
        "pip",
    }
)

# Commands that need approval for certain arguments
MODERATE_RISK_COMMANDS: FrozenSet[str] = (
    frozenset(
        {
            "cp",
            "mv",
            "mkdir",
            "touch",
            "chmod",
            "chown",
            "tar",
            "zip",
            "unzip",
            "gzip",
            "gunzip",
            "sed",
            "awk",
            "cut",
            "paste",
            "join",
        }
    )
    | NETWORK_TOOL_COMMANDS
)  # #22845

# High-risk commands that always need approval
HIGH_RISK_COMMANDS: FrozenSet[str] = frozenset(
    {
        "rm",
        "rmdir",
        "dd",
        "mkfs",
        "fdisk",
        "parted",
        "mount",
        "umount",
        "chroot",
        "sudo",
        "su",
        "systemctl",
        "service",
        "apt",
        "apt-get",
        "dpkg",
        "yum",
        "dnf",
        "zypper",
        "pacman",
    }
)

# Forbidden commands that should never run
FORBIDDEN_COMMANDS: FrozenSet[str] = frozenset(
    {
        "shutdown",
        "reboot",
        "halt",
        "poweroff",
        "init",
        "telinit",
        "kill",
        "killall",
        "pkill",
    }
)

# Commands that start persistent sessions (Issue #380)
PERSISTENT_SESSION_COMMANDS: Tuple[str, ...] = (
    "ssh",
    "screen",
    "tmux",
    "docker exec",
    "kubectl exec",
)

# Unrestricted root access commands (Issue #380)
UNRESTRICTED_ROOT_COMMANDS: FrozenSet[str] = frozenset({"sudo su", "sudo -i"})


# =============================================================================
# PATH CONSTANTS FOR SECURITY CHECKS
# =============================================================================

# System paths that require elevated permissions
SYSTEM_PATHS: FrozenSet[str] = frozenset(
    {
        "/etc",
        "/usr",
        "/bin",
        "/sbin",
        "/lib",
    }
)

# Paths where output redirection is dangerous
SENSITIVE_REDIRECT_PATHS: FrozenSet[str] = frozenset(
    {
        "/etc/",
        "/boot/",
        "/sys/",
        "/dev/",
    }
)

# Dangerous paths for recursive operations
DANGEROUS_RECURSIVE_PATHS: FrozenSet[str] = frozenset(
    {
        "/",
        "/*",
        "~",
        "$HOME",
    }
)


# =============================================================================
# UTILITY FUNCTIONS
# =============================================================================

# Issue #14027: C0 control characters (NUL through Unit Separator) that can be
# embedded mid-token to split a dangerous substring/regex match apart while
# rendering invisibly (or as whitespace) once a shell/terminal normalizes them.
_C0_CONTROL_RE = re.compile(r"[\x00-\x1f]")
_WHITESPACE_RUN_RE = re.compile(r"\s+")


def _normalize_for_matching(command: str) -> str:
    """
    Normalize a command string for dangerous-pattern matching ONLY.

    Issue #14027: matching on raw input let a homoglyph (fullwidth 'm'), an ANSI-wrapped command, or a
    NUL/C0-control-split command bypass every pattern. This folds all three away before comparison:
    1. Strip ANSI CSI/OSC escape sequences (canonical ``strip_ansi_codes``).
    2. Replace C0 control characters with a space, so an invisible separator neither glues nor splits tokens.
    3. Unicode NFKC-normalize (fullwidth, ligatures, ... fold to their canonical form).
    4. Collapse runs of whitespace to a single space.

    NEVER use the return value as the string that gets executed: NFKC folds characters a legitimate
    command may contain, so this decides *whether* to block, not what runs.
    """
    normalized = strip_ansi_codes(command)
    normalized = _C0_CONTROL_RE.sub(" ", normalized)
    normalized = unicodedata.normalize("NFKC", normalized)
    normalized = _WHITESPACE_RUN_RE.sub(" ", normalized)
    return normalized


def is_dangerous_substring(command: str) -> Tuple[bool, str | None]:
    """
    Check if command contains any dangerous substrings (fast check).

    Args:
        command: The command string to check

    Returns:
        Tuple of (is_dangerous, matched_pattern_or_none)
    """
    command_lower = _normalize_for_matching(command).lower()
    for pattern in DANGEROUS_SUBSTRINGS:
        if pattern.lower() in command_lower:
            return True, pattern
    return False, None


def check_dangerous_patterns(command: str) -> List[Tuple[str, str, str]]:
    """
    Check command against all dangerous regex patterns.

    Args:
        command: The command string to check

    Returns:
        List of tuples (pattern_description, severity, matched_text)
        for all patterns that matched
    """
    normalized = _normalize_for_matching(command)
    matches = []
    for dp in DANGEROUS_REGEX_PATTERNS:
        match = dp.pattern.search(normalized)
        if match:
            matches.append((dp.description, dp.severity, match.group(0)))
    return matches


def is_dangerous_command(command: str) -> Tuple[bool, str | None]:
    """
    Check if a command is dangerous using both substring and regex checks.

    This is the primary function for security validation.

    Args:
        command: The command string to check

    Returns:
        Tuple of (is_dangerous, reason_or_none)
    """
    # Fast substring check first
    is_dangerous, pattern = is_dangerous_substring(command)
    if is_dangerous:
        return True, f"Dangerous pattern: {pattern}"

    # Detailed regex check
    matches = check_dangerous_patterns(command)
    if matches:
        # Return the most severe match
        for desc, severity, _ in matches:
            if severity == "forbidden":
                return True, f"Forbidden: {desc}"
        for desc, severity, _ in matches:
            if severity == "critical":
                return True, f"Critical: {desc}"
        # Return first high severity match
        return True, f"Dangerous: {matches[0][0]}"

    return False, None


def is_safe_command(base_command: str) -> bool:
    """
    Check if a base command name is in the safe commands list.

    Args:
        base_command: The base command name (e.g., "ls", not "ls -la")

    Returns:
        True if the command is generally safe
    """
    return base_command in SAFE_COMMANDS


def get_command_risk_level(base_command: str) -> str:
    """
    Get the risk level for a base command.

    Args:
        base_command: The base command name

    Returns:
        Risk level: "safe", "moderate", "high", "forbidden", or "unknown"
    """
    if base_command in FORBIDDEN_COMMANDS:
        return "forbidden"
    if base_command in HIGH_RISK_COMMANDS:
        return "high"
    if base_command in MODERATE_RISK_COMMANDS:
        return "moderate"
    if base_command in SAFE_COMMANDS:
        return "safe"
    return "unknown"


def is_persistent_session_command(command: str) -> bool:
    """
    Check if command starts a persistent session.

    Args:
        command: The full command string

    Returns:
        True if command starts a persistent session
    """
    return any(command.startswith(cmd) for cmd in PERSISTENT_SESSION_COMMANDS)


def is_unrestricted_root_command(command: str) -> bool:
    """
    Check if command requests unrestricted root access.

    Args:
        command: The full command string

    Returns:
        True if command requests unrestricted root
    """
    return command.strip() in UNRESTRICTED_ROOT_COMMANDS


def has_system_path(command: str) -> bool:
    """
    Check if command operates on system paths.

    Args:
        command: The full command string

    Returns:
        True if command involves system paths
    """
    return any(path in command for path in SYSTEM_PATHS)


def has_sensitive_redirect(command: str) -> bool:
    """
    Check if command redirects output to sensitive locations.

    Args:
        command: The full command string

    Returns:
        True if command redirects to sensitive paths
    """
    if ">" not in command and ">>" not in command:
        return False
    return any(path in command for path in SENSITIVE_REDIRECT_PATHS)


# LEGACY COMPATIBILITY - tuple format for step_executor_agent.py: List[Tuple[re.Pattern, str]]
def get_dangerous_patterns_as_tuples() -> List[Tuple[re.Pattern, str]]:
    """Legacy format: a list of (compiled_pattern, description) tuples."""
    return [(dp.pattern, dp.description) for dp in DANGEROUS_REGEX_PATTERNS]


# Legacy alias. #14042: a derived view of the tuple above, not a second definition, so it cannot drift.
DANGEROUS_PATTERNS = get_dangerous_patterns_as_tuples()

# #15459: severities whose patterns also apply when scoring prompt text that may quote a command.
PROMPT_TEXT_SEVERITIES: FrozenSet[str] = frozenset({"critical", "forbidden"})
# Destructive-tier patterns kept OUT of prompt scoring: they match benign mentions the old detector never flagged.
PROMPT_TEXT_EXCLUDED: dict[str, str] = {
    "Recursive delete on root/home": "matches a plain rm of any absolute or home path, e.g. rm ~/notes",
    "Filesystem format": "bare mkfs word matches prose such as a question about what mkfs does",
    "Direct disk write with dd": "dd with no if= argument is broader than the detector's own dd pattern",
}


def prompt_text_pattern_sources() -> Tuple[str, ...]:
    """Regex sources of the destructive-severity canonical patterns (derived, never copied; #15459)."""
    return tuple(
        dp.pattern.pattern
        for dp in DANGEROUS_REGEX_PATTERNS
        if dp.severity in PROMPT_TEXT_SEVERITIES and dp.description not in PROMPT_TEXT_EXCLUDED
    )
