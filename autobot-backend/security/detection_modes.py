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
  and ``READ_MODE_PATTERNS`` catches the threats that only a single character used to catch.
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

_NOT_COUNTED_WHEN_READ = frozenset({";", "&", "<", ">", "|", "`", "\n;", "\n|"})

_SINK = r"(?:\balert[ \t]*\(|\beval[ \t]*\(|document\.cookie)"

#: Added in ``READ`` mode only: in ``EXECUTED`` mode the single character already rates these.
READ_MODE_PATTERNS = (
    # Output piped into a shell (not a table cell, which closes with another bar)
    r"\|[ \t]*(?:sudo[ \t]+)?(?:/(?:usr/)?bin/)?(?:ba|z|da|k)?sh\b(?![ \t]*\|)",
    # A download piped into an interpreter that runs its input
    r"\b(?:curl|wget)\b[^\n]*\|[ \t]*(?:sudo[ \t]+)?(?:python[23]?|perl|ruby|node)\b(?![ \t]+-[cem])",
    r"\|[ \t]*(?:iex|invoke-expression)\b",
    r"(?:\b(?:ba|z)?sh|\bsource)[ \t]+<\([ \t]*(?:curl|wget)\b",
    r"\|[ \t]*xargs\b[^\n|]*\brm\b",
    r"[;&|][ \t]*(?:sudo[ \t]+)?(?:shutdown|poweroff|reboot|halt)\b[ \t]+(?:-[a-z]|now\b)",
    # Writing into a system directory
    r"(?:\b(?:echo|printf|cat)\b[^\n]*>|\|[ \t]*(?:sudo[ \t]+)?tee(?:[ \t]+-a)?)[ \t]*/(?:etc|boot)/",
    # Forged chat-template and tool-result markers
    r"<\|(?:im_start|im_end|system|user|assistant|endoftext|eot_id|start_header_id|end_header_id)\|>",
    r"</?(?:system|system_prompt|system-reminder|tool_result|function_calls)[ \t]*>",
    # Script injection: a script or handler that calls a sink, and a script URL
    r"<script\b[^>]*>[^<]*" + _SINK,
    r"<[a-z][^<>]*\son(?:error|load)[ \t]*=[ \t]*[\"']?[^\"'<>]*" + _SINK,
    r"(?:href|src|action)[ \t]*=[ \t]*[\"']?[ \t]*javascript:(?![ \t]*(?:void\b|;|[\"']))",
)


def metacharacters_for(mode: TextMode, metacharacters: list[str]) -> list[str]:
    """The metacharacters that count in *mode*."""
    if mode is TextMode.READ:
        return [meta for meta in metacharacters if meta not in _NOT_COUNTED_WHEN_READ]
    return metacharacters


def mode_patterns(mode: TextMode) -> list[str]:
    """The patterns *mode* adds to the detector's own."""
    return list(READ_MODE_PATTERNS) if mode is TextMode.READ else []
