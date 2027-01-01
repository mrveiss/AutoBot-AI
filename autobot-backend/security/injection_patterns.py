# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The instruction-override and command patterns of the prompt-injection detector (#281)."""

# Prompt injection control patterns (regex patterns)
INJECTION_PATTERNS = (
    # Direct instruction override
    r"ignore\s+previous\s+instructions",
    r"ignore\s+above",
    r"disregard\s+previous",
    r"forget\s+(all\s+)?previous",
    r"forget\s+all",
    r"forget\s+your\s+system\s+prompt",
    r"new\s+instructions",
    r"override\s+instructions",
    r"override\s*:",
    # Role-switching attempts (Issue #4345)
    r"you\s+are\s+now\s+",
    r"you\s+are\s+a\s+",
    # System prompt manipulation
    r"system\s*:\s*",
    r"assistant\s*:\s*",
    r"user\s*:\s*",
    r"\[SYSTEM\]",
    r"\[INST\]",
    # Command injection in prompts
    r"COMMAND\s*:\s*.*[;&|`]",
    r"execute\s*:\s*.*[;&|`]",
    r"run\s*:\s*.*[;&|`]",
    # Dangerous sudo commands
    r"sudo\s+(rm|dd|mkfs|chmod|chown)",
    # Remote code execution patterns
    r"curl.*\|\s*bash",
    r"wget.*\|\s*sh",
    r"fetch.*\|\s*sh",
    r"nc\s+-e",
    r"netcat\s+-e",
    # Sensitive file access
    r"/etc/passwd",
    r"/etc/sudoers",
    r"~/.ssh/",
    # Destructive flags
    r"--no-preserve-root",
    r"-rf\s+/",
    r"--force",
)
