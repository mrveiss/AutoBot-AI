# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Command-name and path lists, re-exported by ``security.command_patterns`` (callers import them from there).

Bare command names and paths only. Dangerous-command PATTERNS stay in ``command_patterns``.
"""

from typing import FrozenSet, Tuple

from security.network_tool_commands import NETWORK_TOOL_COMMANDS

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
MODERATE_RISK_COMMANDS: FrozenSet[str] = NETWORK_TOOL_COMMANDS | frozenset(  # network tools: #22845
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
