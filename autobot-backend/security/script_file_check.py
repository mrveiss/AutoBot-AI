# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22929, #23123: an interpreter given a script file runs code nobody inspected, so the line is HIGH risk.

One class, one rule, for every interpreter in ``INTERPRETERS`` (the shells come from ``security.docker_unwrap``'s
table, not a second list): ``python x.py``, ``node x.js``, ``bash script.sh`` and ``sh < file``. HIGH needs approval,
and an unattended run refuses (``CommandRunPolicy.refuse_approval``). What stays at its current rating:

- inline code (``-c``, ``-e``, ``-E``, ``--eval`` ...), which the other checks read as written;
- no operand at all (``python --version``, a bare ``sh`` reading stdin, ``bash -s``);
- ``-m <module>``: the module is named, not a file operand, and it resolves from the installed packages, which is
  how ``python -m pip`` and ``python -m pytest`` are used. (A module an agent just wrote into the working directory
  runs the same way; that gap is the module-path question, not this rule.)
"""

import itertools
import os
import re
from typing import List

from security.docker_unwrap import SHELL_BINARIES, command_args, strip_docker_quoting

_PYTHON_VERSIONS = frozenset(f"python3.{minor}" for minor in range(6, 20))
INTERPRETERS = (
    SHELL_BINARIES
    | _PYTHON_VERSIONS
    | frozenset(
        {"python", "python2", "python3", "node", "nodejs", "deno", "bun", "perl", "ruby", "php", "lua", "tclsh"}
    )
)
# Options whose next token is their value, not the script.
_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file", "-W", "-X", "--require"})
# Options after which the next operand is code, not a file.
_INLINE_OPTS = frozenset({"-r", "-p", "--eval", "--print", "--command"})
_LINE_END = frozenset({"|", "||", "&&", ";", "&", "|&"})
_REDIRECT_RE = re.compile(r"^(?:\d*|&)(?P<op><<<|<<|>>|<|>)(?P<target>.*)$")


def _is_inline(tok: str) -> bool:
    """True for an option that makes the interpreter run a string: ``-c``/``-e``/``-E`` (also in a bundle)."""
    short_bundle = tok.startswith("-") and not tok.startswith("--") and any(c in tok[1:] for c in "ceE")
    return short_bundle or tok in _INLINE_OPTS


def _redirect(tok: str, nxt: str | None) -> tuple[bool, int]:
    """``(a file is read as the program, tokens consumed)`` for a redirection token; ``(False, 0)`` if not one.

    Only ``< file`` feeds a program from a file; ``<<``/``<<<`` carry the text itself, ``>`` writes.
    """
    match = _REDIRECT_RE.match(tok)
    if not match:
        return False, 0
    target = match["target"] or nxt
    consumed = 1 if match["target"] or nxt is None else 2
    return match["op"] == "<" and bool(target), consumed


def _runs_operand_file(words: List[str], modules_ok: bool) -> bool:
    """True when the words after the interpreter name a script file (or ``< file``) before any inline code."""
    i = 1
    while i < len(words):
        tok = words[i]
        file_read, consumed = _redirect(tok, words[i + 1] if i + 1 < len(words) else None)
        if consumed:
            if file_read:
                return True
            i += consumed
        elif tok == "--":
            return i + 1 < len(words)
        elif tok == "-":
            i += 1
        elif tok.startswith("-"):
            if _is_inline(tok) or (modules_ok and tok.startswith("-m")):
                return False
            i += 2 if tok in _VALUE_OPTS else 1
        else:
            return True
    return False


def script_file_findings(tokens: List[str]) -> List[str]:
    """``["<interpreter> runs a file that was not inspected"]`` when the command hands a file to an interpreter."""
    head = command_args(tokens, INTERPRETERS)
    if not head:
        return []
    words = [strip_docker_quoting(t) for t in itertools.takewhile(lambda t: t not in _LINE_END, head)]
    base = os.path.basename(words[0])
    if _runs_operand_file(words, modules_ok=base not in SHELL_BINARIES):
        return [f"{base} runs a file that was not inspected"]
    return []
