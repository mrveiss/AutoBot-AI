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
    subcommands: FrozenSet[str] = frozenset()  # a first word that names an action, not a file (``deno run``)
    inline_subcommands: FrozenSet[str] = frozenset()  # a first word whose operand is code (``deno eval``)


_SHELL = _Family("c", "oO", value_longs=frozenset({"--rcfile", "--init-file"}))
_PYTHON = _Family("c", "WX", value_longs=frozenset({"--check-hash-based-pycs"}), modules=True)
_NODE = _Family("ep", "r", frozenset({"--eval", "--print"}), frozenset({"--require", "--import", "--loader"}))
_NO_OPTIONS = _Family("", "")  # a head that names no known interpreter: no option runs inline code
_BUN = _NODE._replace(subcommands=frozenset({"run"}))
_DENO = _NODE._replace(subcommands=frozenset({"run"}), inline_subcommands=frozenset({"eval"}))
_FAMILIES = {
    "node": _NODE,
    "nodejs": _NODE,
    "bun": _BUN,
    "deno": _DENO,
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
    name, attached = tok.partition("=")[::2] if tok.startswith("--") else (tok, "")
    if name in fam.inline_longs:  # ``--eval=CODE`` carries its code: no next token is consumed
        return True, False
    if tok.startswith("--"):
        return False, name in fam.value_longs and not attached
    letters = tok[1:]
    for n, ch in enumerate(letters):
        if ch in fam.inline and tok[0] == "-":
            return True, False
        if ch in fam.value:
            return False, n == len(letters) - 1
        if ch in fam.attached:
            return False, False
    return False, False


def redirection(tok: str, nxt: str | None) -> tuple[str, int]:
    """``(operator, tokens consumed)`` of a redirection token (``>``, ``2>``, ``&>``, ``< f``); ``("", 0)`` if none.

    Only ``< file`` feeds a program from a file; ``<<``/``<<<`` carry the text itself, ``>`` writes.
    """
    match = _REDIRECT_RE.match(tok)
    if not match:
        return "", 0
    return match["op"], 1 if match["target"] or nxt is None else 2


def _sets_stdin(tok: str, fam: _Family) -> bool:
    """True for a shell option token carrying ``-s``: the program is read from stdin, operands are its arguments."""
    if fam is not _SHELL or not tok.startswith("-") or tok.startswith("--"):
        return False
    letters = tok[1:]
    cut = next((n for n, ch in enumerate(letters) if ch in fam.value), len(letters))
    return "s" in letters[:cut]


def _is_option(tok: str, fam: _Family) -> bool:
    """True for an option word of this family (the shells also take ``+o`` / ``+x``)."""
    return tok.startswith("-") or (fam is _SHELL and tok.startswith("+") and len(tok) > 1)


def _runs_operand_file(words: List[str], fam: _Family, literal: FrozenSet[str] = frozenset()) -> bool:
    """True when the words after the interpreter name a script file (or ``< file``) before any inline code.

    ``literal``: words the line quoted, so a ``'>job.py'`` is a file name, not a redirection."""
    i, stdin_mode, first = 1, False, True
    while i < len(words):
        tok = words[i]
        op, consumed = ("", 0) if tok in literal else redirection(tok, words[i + 1] if i + 1 < len(words) else None)
        if op == "<":
            return True
        if consumed:
            i += consumed
        elif tok == "--":
            if not stdin_mode:
                return i + 1 < len(words)
            i += 1
        elif tok == "-":
            i += 1
        elif _is_option(tok, fam):
            inline, takes_next = _read_option(tok, fam)
            if inline or (fam.modules and tok.startswith("-m")):
                return False
            stdin_mode, i = stdin_mode or _sets_stdin(tok, fam), i + (2 if takes_next else 1)
        elif first and tok in fam.inline_subcommands:
            return False
        elif stdin_mode or (first and tok in fam.subcommands):
            first, i = False, i + 1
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


def _quoted_redirect_words(words: List[str], command: str) -> FrozenSet[str]:
    """Words that look like a redirection but that the command line quoted or escaped: ``python '>job.py'``.

    ``shlex`` has dropped the quotes, so the raw line is searched; a word found in both forms counts as quoted,
    which is the stricter reading (it is then an operand, not an ignored redirection).
    """
    redirect_like = (w for w in words if _REDIRECT_RE.match(w))
    return frozenset(w for w in redirect_like if any(form in command for form in (f"'{w}'", f'"{w}"', "\\" + w)))


def script_file_findings(tokens: List[str], unquoted_separators: bool = True, command: str = "") -> List[str]:
    """``["<interpreter> runs a file that was not inspected"]`` when the command hands a file to an interpreter."""
    head = command_args(tokens, INTERPRETERS)
    if not head:
        return []
    # ``shlex`` has dropped the quotes: a token ``|`` is a file name unless the line itself has an unquoted separator.
    ends = _LINE_END if unquoted_separators else frozenset()
    words = [strip_docker_quoting(t) for t in itertools.takewhile(lambda t: t not in ends, head)]
    base = _interpreter_base(words[0])
    if _runs_operand_file(words, _family(base), _quoted_redirect_words(words, command)):
        return [f"{base} runs a file that was not inspected"]
    return []
