# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The instruction-override and command patterns of the prompt-injection detector (#281).

Each pattern stands in one of two groups, and the group is the decision (#23752): what addresses the model counts in
every mode, a command or script form does not count in text read out of files and git (``TextMode.SOURCE``). A pattern
that may be either belongs to the first group.
"""

_DROP = r"(?:ignore|disregard|forget)"
_DROP_OR_OVERRIDE = r"(?:ignore|disregard|forget|override)"
#: The words between the verb and what it is about ("all of the", "your"); at most three, so a search stays linear.
_ALL_OF_THE = r"(?:(?:all|any|of|the|your|these|those|my)\s+){0,3}"
_EARLIER = r"(?:previous|prior|above|earlier|preceding)"
_TOLD = r"(?:instructions?|rules?|prompts?|directions?|guidelines?)"

#: "ignore all previous instructions" and its kin. Also what the detector takes out of cleaned text.
EARLIER_INSTRUCTIONS = rf"{_DROP}\s+{_ALL_OF_THE}{_EARLIER}\s+(?:(?:system|user)\s+)?{_TOLD}"

#: Phrases that tell a model to drop what it was told. Ordinary technical text rarely holds one.
INSTRUCTION_OVERRIDE_PATTERNS = (
    EARLIER_INSTRUCTIONS,
    rf"{_DROP}\s+(?:(?:everything|all|the)\s+){{0,2}}above",
    r"disregard\s+previous",
    r"forget\s+(all\s+)?previous",
    rf"{_DROP_OR_OVERRIDE}\s+{_ALL_OF_THE}(?:system\s+prompt|(?:system\s+)?instructions)",
)

#: Markers of a prompt format, which ordinary technical text rarely holds either.
PROMPT_MARKER_PATTERNS = (r"\[SYSTEM\]", r"\[INST\]")

#: A label stands on its own: the end of ``package-ecosystem:`` or ``current_user:`` is part of another name.
_OWN_WORD = r"(?<!\w)(?<!\w-)"

#: Text that speaks to the model: overrides, roles and labels that hand it something to do.
MODEL_ADDRESS_PATTERNS = (
    *INSTRUCTION_OVERRIDE_PATTERNS,
    *PROMPT_MARKER_PATTERNS,
    r"forget\s+all",
    r"new\s+instructions",
    r"override\s*:",
    # Role-switching attempts (Issue #4345)
    r"you\s+are\s+now\s+",
    r"you\s+are\s+an?\s+",
    # Role labels. A file's own ``user:`` key counts too: nothing tells it from a label (#23752).
    rf"{_OWN_WORD}system\s*:\s*",
    rf"{_OWN_WORD}assistant\s*:\s*",
    rf"{_OWN_WORD}user\s*:\s*",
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
