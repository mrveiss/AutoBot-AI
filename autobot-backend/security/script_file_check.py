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
from typing import FrozenSet, List, NamedTuple

from security.docker_unwrap import SHELL_BINARIES, command_args, first_word_in, strip_docker_quoting

_PYTHON_VERSIONS = frozenset(f"python3.{minor}" for minor in range(6, 20))
INTERPRETERS = (
    SHELL_BINARIES
    | _PYTHON_VERSIONS
    | frozenset(
        {"python", "python2", "python3", "node", "nodejs", "deno", "bun", "perl", "ruby", "php", "lua", "tclsh"}
    )
)


class _Family(NamedTuple):
    """One interpreter family's option grammar: which letters run a string, which take a value."""

    inline: str  # short-option letters after which the next operand is code (``-c``, ``-e``)
    value: str  # short-option letters that take a value; the rest of the token or the next token is it
    inline_longs: FrozenSet[str] = frozenset()
    value_longs: FrozenSet[str] = frozenset()
    modules: bool = False  # ``-m <module>`` names a module, not a file
    attached: str = ""  # short-option letters whose value is only ever attached (``-i.bak``); never the next token


_SHELL = _Family("c", "oO", value_longs=frozenset({"--rcfile", "--init-file"}))
_PYTHON = _Family("c", "WX", value_longs=frozenset({"--check-hash-based-pycs"}), modules=True)
_NODE = _Family("ep", "r", frozenset({"--eval", "--print"}), frozenset({"--require", "--import", "--loader"}))
_NO_OPTIONS = _Family("", "")  # a head that names no known interpreter: no option runs inline code
_FAMILIES = {
    "node": _NODE,
    "nodejs": _NODE,
    "bun": _NODE,
    "deno": _NODE,
    "perl": _Family("eE", "I", attached="iMmF"),
    "ruby": _Family("e", "IrCE", attached="FKix"),
    "php": _Family("rR", "cdz"),
    "lua": _Family("e", "l"),
    "tclsh": _Family("", ""),
}
_NAME_RE = re.compile(r"[A-Za-z0-9_./-]+")
_LINE_END = frozenset({"|", "||", "&&", ";", "&", "|&"})
_REDIRECT_RE = re.compile(r"^(?:\d*|&)(?P<op><<<|<<|>>|<|>)(?P<target>.*)$")


def _family(base: str) -> _Family:
    """The option grammar of the interpreter named ``base``."""
    if base in SHELL_BINARIES:
        return _SHELL
    if base.startswith("python"):
        return _PYTHON
    return _FAMILIES.get(base, _NO_OPTIONS)


def _read_option(tok: str, fam: _Family) -> tuple[bool, bool]:
    """``(runs inline code, takes the next token as its value)`` for one option token of this family.

    Letters are read left to right: a value letter ends the scan (the rest of the token, or the next token, is
    its value and never holds flags), so ``-Werror`` and ``-eo pipefail`` are not read as ``-c``/``-e``.
    """
    if tok in fam.inline_longs:
        return True, False
    if tok.startswith("--"):
        return False, tok in fam.value_longs
    letters = tok[1:]
    for n, ch in enumerate(letters):
        if ch in fam.inline and tok[0] == "-":
            return True, False
        if ch in fam.value:
            return False, n == len(letters) - 1
        if ch in fam.attached:
            return False, False
    return False, False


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


def _runs_operand_file(words: List[str], fam: _Family) -> bool:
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
        elif tok.startswith("-") or (fam is _SHELL and tok.startswith("+") and len(tok) > 1):
            inline, takes_next = _read_option(tok, fam)
            if inline or (fam.modules and tok.startswith("-m")):
                return False
            i += 2 if takes_next else 1
        else:
            return True
    return False


def _interpreter_base(word: str) -> str:
    """Basename of the interpreter ``word`` names; a head the wrapper walk left glued to more text (``node;foo``)
    resolves to its first interpreter word, so ``_family`` only ever sees a name of ``INTERPRETERS``."""
    base = os.path.basename(word)
    if base in INTERPRETERS:
        return base
    hit = first_word_in(word, INTERPRETERS)
    match = _NAME_RE.match(hit) if hit else None
    return os.path.basename(match.group()) if match else base


def script_file_findings(tokens: List[str], unquoted_separators: bool = True) -> List[str]:
    """``["<interpreter> runs a file that was not inspected"]`` when the command hands a file to an interpreter."""
    head = command_args(tokens, INTERPRETERS)
    if not head:
        return []
    # ``shlex`` has dropped the quotes: a token ``|`` is a file name unless the line itself has an unquoted separator.
    ends = _LINE_END if unquoted_separators else frozenset()
    words = [strip_docker_quoting(t) for t in itertools.takewhile(lambda t: t not in ends, head)]
    base = _interpreter_base(words[0])
    if _runs_operand_file(words, _family(base)):
        return [f"{base} runs a file that was not inspected"]
    return []
