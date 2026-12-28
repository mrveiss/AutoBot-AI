# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One option grammar for the detectors that find a command behind its options (#22000).

``ssh -p 22 user@host``, ``git -C dir commit`` and ``git -c x=y rebase`` carry an option whose value is
the NEXT token. A run written as ``(?:-\\S+\\s+)*`` stops at that value and misses the command. The run
built here consumes ``-X value`` for each listed single-letter flag, and any other ``-option`` alone.

The three alternatives are told apart by the character after the dash, so each option has exactly one way
to match and a failing search is linear (no ``py/redos``): ``-X`` followed by whitespace takes a value;
``-X`` followed by more text has the value attached (``-p22``); any other letter is a flag on its own.
"""

from autobot_shared.regex_whitespace import NOT_WS, WS, WS_CHARS


def option_run(valued_flags: str) -> str:
    """A regex fragment for zero or more options, each ending in whitespace.

    *valued_flags* is the letters of the single-dash options that take a separate value, e.g. ``"pilFJo"``.
    """
    return (
        f"(?:-[{valued_flags}]{WS}+{NOT_WS}+{WS}+"
        f"|-[{valued_flags}]{NOT_WS}+{WS}+"
        f"|-[^{valued_flags}{WS_CHARS}]{NOT_WS}*{WS}+)*"
    )


#: ``git -c name=value`` and ``git -C dir`` (``-C`` is case-sensitive; ``-c`` is not ``-C``).
GIT_VALUED_FLAGS = "cC"
