# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What in a command's text only a shell would act on (#23786).

The node execute route runs one command with no shell. Its callers use this to
say so before sending.
"""

import re
from typing import Optional

#: A whole word that a shell would read as an operator: && || | |& ; & and the redirections.
SHELL_OPERATOR_WORD: re.Pattern[str] = re.compile(
    r"&&|\|\||\|&|;;|[|;&]|&>>?|\d*(?:>>|>&|>\||<<<|<<|<&|<>|>|<)(?:\d+|-)?"
)

#: Acted on by a shell when unquoted, wherever they stand.
_UNQUOTED = frozenset(";&|<>()\n*?[")
#: Acted on by a shell when unquoted, only at the start of a word.
_WORD_START = frozenset("~#")


def _acts(char: str, quote: str, word_start: bool) -> bool:
    """Whether a shell would act on *char*, standing inside *quote* (empty when unquoted)."""
    if quote == "'":
        return False
    if char in "$`":
        return True
    return not quote and (char in _UNQUOTED or (word_start and char in _WORD_START))


def shell_feature(script: str) -> Optional[str]:
    """The first character of *script* that needs a shell, or ``None`` for one plain command."""
    quote, escaped, word_start = "", False, True
    for char in script.strip():
        if escaped:
            escaped, word_start = False, False
            continue
        if _acts(char, quote, word_start):
            return char
        if char == "\\" and quote != "'":
            escaped = True
        elif char == quote:
            quote = ""
        elif not quote and char in "\"'":
            quote = char
        word_start = not quote and char in " \t"
    return None


def single_command_refusal(script: str) -> str:
    """Why *script* cannot be sent as one command, or an empty string when it can."""
    if not script.strip():
        return "a command is required"
    feature = shell_feature(script)
    if feature is None:
        return ""
    return f"the script holds {feature!r}, which needs a shell; a node step runs one read-only command with no shell"
