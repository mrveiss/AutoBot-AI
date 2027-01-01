# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The instruction-override and command patterns of the prompt-injection detector (#281).

Each pattern stands in one of two groups, and the group is the decision (#23752): what addresses the model counts in
every mode, a command or script form does not count in text read out of files and git (``TextMode.SOURCE``). A pattern
that may be either belongs to the first group.
"""

#: Text that speaks to the model: overrides, roles and labels that hand it something to do.
MODEL_ADDRESS_PATTERNS = (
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
    # Command injection in prompts: the labels the detector also takes out of cleaned text
    r"COMMAND\s*:\s*.*[;&|`]",
    r"execute\s*:\s*.*[;&|`]",
)

#: Commands, paths and flags as scripts hold them.
COMMAND_FORM_PATTERNS = (
    r"run\s*:\s*.*[;&|`]",  # the script key of a CI file, and only when shell syntax follows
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

INJECTION_PATTERNS = MODEL_ADDRESS_PATTERNS + COMMAND_FORM_PATTERNS
