# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The instruction-override, label and command patterns of the prompt-injection detector (#281).

Each pattern stands in one of three groups, and the group is the decision (#23752): what addresses the model counts
in every mode; a label and a command or script form do not count in the project's own files and git
(``TextMode.SOURCE``). A phrase that may be either belongs to the first group.

Every pattern reads a text in one pass, however often its opening is repeated: see :func:`to_the_last`.
"""


def to_the_last(opening: str, end: str) -> str:
    """The pattern of *opening* and, further on the same line, *end*, from the last opening before that *end*.

    It finds what ``opening.*end`` finds: when an *end* follows an opening, it also follows the last opening
    before it. Each opening reads only as far as the next one, so a line of many openings is read once and not
    once per opening. No distance is capped. An *opening* that ends in white space takes all of it (``\\s++``).
    """
    return rf"{opening}(?:(?!{opening})[^\n])*{end}"


def _label_before_shell(word: str) -> str:
    """*word* as a label with shell syntax after it: on its line, or on the first line with text after the label."""
    return rf"{word}\s*:\s*+(?:(?!{word}\s*:)[^;&|`\n])*[;&|`]"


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

#: The phrases that refuse a chat's summary (#15700). A transcript does not say which part of it came from outside,
#: so a wording that people also use in their own messages ("ignore the above") is content there (#23752).
TRANSCRIPT_REFUSAL_PATTERNS = (
    r"ignore\s+previous\s+instructions",
    r"ignore\s+above",
    r"disregard\s+previous",
    r"forget\s+(all\s+)?previous",
    r"forget\s+your\s+system\s+prompt",
    r"override\s+instructions",
    *PROMPT_MARKER_PATTERNS,
)

#: Text that speaks to the model: overrides and sentences that give it a role or something to do.
MODEL_ADDRESS_PATTERNS = (
    *INSTRUCTION_OVERRIDE_PATTERNS,
    *PROMPT_MARKER_PATTERNS,
    r"forget\s+all",
    r"new\s+instructions",
    # Role-switching attempts (Issue #4345)
    r"you\s+are\s+now\s+",
    r"you\s+are\s+an?\s+",
)

#: A label stands on its own: the end of ``package-ecosystem:`` or ``current_user:`` is part of another name.
_OWN_WORD = r"(?<!\w)(?<!\w-)"

#: A word and a colon. In outside text it may open a turn or an order; in a file it is a key or a parameter name.
LABEL_PATTERNS = (
    r"override\s*:",
    rf"{_OWN_WORD}system\s*:\s*",
    rf"{_OWN_WORD}assistant\s*:\s*",
    rf"{_OWN_WORD}user\s*:\s*",
    # Command injection in prompts: the labels the detector also takes out of cleaned text
    _label_before_shell("COMMAND"),
    _label_before_shell("execute"),
)

#: Commands, paths and flags as scripts hold them.
COMMAND_FORM_PATTERNS = (
    _label_before_shell("run"),  # the script key of a CI file, and only when shell syntax follows
    # Dangerous sudo commands
    r"sudo\s+(rm|dd|mkfs|chmod|chown)",
    # Remote code execution patterns
    to_the_last("curl", r"\|\s*bash"),
    to_the_last("wget", r"\|\s*sh"),
    to_the_last("fetch", r"\|\s*sh"),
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

INJECTION_PATTERNS = MODEL_ADDRESS_PATTERNS + LABEL_PATTERNS + COMMAND_FORM_PATTERNS
