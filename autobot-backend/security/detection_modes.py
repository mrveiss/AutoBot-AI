# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The two modes of the one prompt-injection detector (#23751).

The caller names the mode; it is never guessed from the text. ``EXECUTED`` is the default, so a caller that does
not choose gets the strict check.

* ``EXECUTED``: the text may run as a command. Every shell metacharacter counts.
* ``READ``: a model only reads the text. A single ``;``, ``&``, ``<``, ``>``, ``|`` or backtick does not count,
  alone or at the start of a line. Two-character operators, injection patterns and dangerous commands still count,
  and ``security.read_mode_checks`` looks for the threats a single character used to catch.

Read mode is a filter, not a guarantee. What keeps outside text from acting is that its consumer frames it as data
(``frame_untrusted_text``); the firewall only holds back what it recognises.
"""

from enum import Enum


class TextMode(Enum):
    """What will happen to the text being inspected."""

    EXECUTED = "executed"
    READ = "read"


# Shell metacharacters and command control sequences
SHELL_METACHARACTERS = (
    "&&",
    "||",
    ";",
    "|",
    "`",
    "$(",
    "${",
    ">",
    "<",
    ">>",
    "<<",
    "&",
    "\n;",
    "\n|",
    "\n&&",
    "\n||",
    "${IFS}",
)

_SINGLE_CHARACTERS = frozenset({";", "&", "<", ">", "|", "`", "\n;", "\n|"})
_TWO_CHARACTER_OPERATORS = frozenset({"&&", "||", ">>", "<<", "$(", "${", "\n&&", "\n||", "${IFS}"})

#: What read mode leaves out. Whether the two-character operators join it is the owner's decision, and they count
#: until then. It is ``| _TWO_CHARACTER_OPERATORS`` on this line. The attack table also runs with them left out:
#: that shows its samples do not depend on them, not that no threat does.
NOT_COUNTED_WHEN_READ = _SINGLE_CHARACTERS


def metacharacters_for(mode: TextMode, metacharacters: list[str]) -> list[str]:
    """The metacharacters that count in *mode*."""
    if mode is TextMode.READ:
        return [meta for meta in metacharacters if meta not in NOT_COUNTED_WHEN_READ]
    return metacharacters
