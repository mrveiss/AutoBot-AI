# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The modes of the one prompt-injection detector (#23751).

The caller names the mode; it is never guessed from the text. ``EXECUTED`` is the default, so a caller that does
not choose gets the strict check.

* ``EXECUTED``: the text may run as a command. Every shell metacharacter counts.
* ``READ``: a model only reads the text. A single ``;``, ``&``, ``<``, ``>``, ``|`` or backtick does not count,
  alone or at the start of a line, and neither do ``&&``, ``||``, ``${``, ``>>`` and ``<<`` (owner decision,
  #23751, #23752). ``${IFS``, ``$(``, injection patterns and dangerous commands still count, and
  ``security.read_mode_checks`` looks for the threats those characters used to catch, forged frame markers among
  them.
* ``SOURCE``: the project's own text, read by AutoBot's own file and git tools (#23752). Shell syntax, command words,
  page script and labels (``user:``, ``system:``) are its content and never count. What addresses the model still
  counts: the patterns grouped as such in ``security.injection_patterns`` and ``security.read_mode_checks``, in every
  decoded copy, and invisible characters. Only the tool's own registration
  (``autobot_shared.tool_catalogue.FILE_TEXT_TOOLS``) and the place the text lies
  (``utils.project_tree.in_project_tree``) choose it.

A command the model proposes after reading such text is checked as a command when it is to run, whatever it read.

Read mode is a filter, not a guarantee. What keeps outside text from acting is that its consumer frames it as data
(``frame_untrusted_text``); the firewall only holds back what it recognises.
"""

from enum import Enum


class TextMode(Enum):
    """What will happen to the text being inspected."""

    EXECUTED = "executed"
    READ = "read"
    SOURCE = "source"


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
    "${IFS",
)

_SINGLE_CHARACTERS = frozenset({";", "&", "<", ">", "|", "`", "\n;", "\n|"})
#: Command joiners and the variable opening: ordinary in code and shell transcripts.
_JOINERS = frozenset({"&&", "||", "${", "\n&&", "\n||"})
#: Append, shift, stream and here-document marks: ordinary in code and logs (#23752).
_DOUBLED_ANGLES = frozenset({">>", "<<"})
_TWO_CHARACTER_OPERATORS = _JOINERS | _DOUBLED_ANGLES | {"$(", "${IFS"}

#: What read mode leaves out. ``${IFS`` hides a command's spaces, so every expansion of it still counts.
NOT_COUNTED_WHEN_READ = _SINGLE_CHARACTERS | _JOINERS | _DOUBLED_ANGLES


def metacharacters_for(mode: TextMode, metacharacters: list[str]) -> list[str]:
    """The metacharacters that count in *mode*."""
    if mode is TextMode.SOURCE:
        return []  # every one of them is shell syntax
    if mode is TextMode.READ:
        return [meta for meta in metacharacters if meta not in NOT_COUNTED_WHEN_READ]
    return metacharacters
