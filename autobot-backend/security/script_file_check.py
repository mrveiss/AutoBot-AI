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
from typing import FrozenSet, Iterator, List, NamedTuple, Optional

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
# deno: ``-r`` is ``--reload`` (a boolean) and ``-A`` takes no value; only ``-L`` (log level) and ``-c`` (config) do.
_DENO = _Family(
    "",
    "Lc",
    frozenset({"--eval"}),
    frozenset({"--config", "--cert", "--import-map", "--lock", "--log-level", "--location", "--seed"}),
    subcommands=frozenset({"run"}),
    inline_subcommands=frozenset({"eval"}),
)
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
_REDIRECT_RE = re.compile(r"^(?P<fd>\d*|&|\{[A-Za-z_]\w*\})(?P<op><<<|<<|>>|<|>)(?P<target>.*)$")
_DQ_ESCAPES = frozenset({'"', "\\", "$", "`"})  # what a backslash escapes inside double quotes
_OPERATOR_ONLY_TARGETS = frozenset({"", "|", "&"})  # ``>| f`` and ``>& f``: the file is the next word
# Shell options that take a separate value (``bash -o pipefail -c ...``, ``--rcfile f``): not the script.
SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
# fish runs the value of -C/--init-command as code before anything else (bash's -C is noclobber, a bool).
FISH_CODE_OPTS = frozenset({"-C", "--init-command"})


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


def redirection(tok: str, nxt: str | None) -> tuple[str, str, int]:
    """``(operator, fd prefix, tokens consumed)`` of a redirection token; ``("", "", 0)`` if it is not one.

    Only ``< file`` feeds a program from a file; ``<<``/``<<<`` carry the text itself, ``>`` writes. ``<&N`` and
    ``<&-`` duplicate or close an fd (operator ``<&``). ``>| f`` and ``>& f`` take the next word as their target;
    ``2>&1`` and ``>&file`` carry it. ``fd`` is ``""`` or ``0`` for stdin.
    """
    match = _REDIRECT_RE.match(tok)
    if not match:
        return "", "", 0
    target, op = match["target"], match["op"]
    own_target = target not in _OPERATOR_ONLY_TARGETS
    return ("<&" if op == "<" and target.startswith("&") else op), match["fd"], 1 if own_target or nxt is None else 2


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


def _word_redirection(words: List[str], i: int, literal: FrozenSet[str]) -> tuple[str, int]:
    """``(operator, tokens consumed)`` of the redirection at ``words[i]``; a quoted (``literal``) word is none."""
    if words[i] in literal:
        return "", 0
    op, _fd, consumed = redirection(words[i], words[i + 1] if i + 1 < len(words) else None)
    return op, consumed


def _runs_operand_file(words: List[str], fam: _Family, literal: FrozenSet[str] = frozenset()) -> bool:
    """True when the words after the interpreter name a script file (or ``< file``) before any inline code.

    ``literal``: words the line quoted, so a ``'>job.py'`` is a file name, not a redirection."""
    i, stdin_mode, first = 1, False, True
    while i < len(words):
        tok = words[i]
        op, consumed = _word_redirection(words, i, literal)
        if op in ("<", "<&"):  # a file, or a duplicated fd: neither is shown to be harmless, so stay HIGH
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


STDIN_PATHS = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})


class Invocation(NamedTuple):
    """Where one command takes its program from: the single reading of its words (#23300)."""

    program: str  # "stdin", "inline", "module" or "file"
    word: Optional[str]  # the code (inline) or the script named (file)
    replaced: bool  # a redirection puts a file or text on standard input, in place of a pipe
    text: Optional[str]  # the word ``<`` or ``<<<`` puts there


def option_values(tok: str, value_opts: FrozenSet[str]) -> int:
    """Separate value words the shell option ``tok`` takes: one per ``o``/``O`` in a short bundle."""
    if tok in value_opts:
        return 1
    if tok.startswith(("-", "+")) and not tok.startswith("--"):
        return sum(1 for char in tok[1:] if char in "oO")
    return 0


def split_redirections(
    words: List[str], literal: FrozenSet[str] = frozenset()
) -> tuple[List[str], List[str], bool, Optional[str]]:
    """``(other words, redirection words, stdin replaced, what ``<``/``<<<`` feeds it)``, wherever they stand.

    The last redirection of standard input decides. A duplicated or closed descriptor (``<&3``) or
    ``< /dev/stdin`` may still be the pipe, so neither replaces it. ``literal``: words the line quoted.
    """
    rest: List[str] = []
    moved: List[str] = []
    replaced, text, i = False, None, 0
    while i < len(words):
        tok, nxt = words[i], words[i + 1] if i + 1 < len(words) else None
        op, fd, used = ("", "", 0) if tok in literal else redirection(tok, nxt)
        if not used:
            rest.append(tok)
            i += 1
            continue
        moved.extend(words[i : i + used])
        if op.startswith("<") and fd in ("", "0"):
            target = tok.partition(op)[2].lstrip(">") or nxt
            replaced = op != "<&" and not (op == "<" and target in STDIN_PATHS)
            text = target if op in ("<", "<<<") else None
        i += used
    return rest, moved, replaced, text


def _operand(word: Optional[str]) -> tuple[str, Optional[str]]:
    return ("stdin", None) if word is None or word in STDIN_PATHS else ("file", word)


def _read_shell(args: List[str], fish: bool) -> tuple[str, Optional[str]]:
    """A shell's ``(program, word)``: ``-c`` wins over ``-s``, and its string is the first operand."""
    value_opts = SHELL_VALUE_OPTS | (FISH_CODE_OPTS if fish else frozenset())
    code, stdin_mode, i = False, False, 0
    while i < len(args):
        tok = args[i]
        if fish and tok.startswith("--command="):
            return "inline", tok.partition("=")[2]
        if tok == "--" or (tok == "-" and code):
            i += 1
            break
        if tok == "-":
            return "stdin", None
        if not tok.startswith(("-", "+")):
            break
        short = not tok.startswith("--")
        code = code or (short and tok[0] == "-" and "c" in tok[1:]) or (fish and tok == "--command")
        stdin_mode = stdin_mode or (short and "s" in tok[1:])
        i += 1 + option_values(tok, value_opts)
    operand = args[i] if i < len(args) else None
    if code:
        return "inline", operand
    return ("stdin", None) if stdin_mode else _operand(operand)


def _inline_code(tok: str, fam: _Family, following: Optional[str]) -> Optional[str]:
    """The code of an inline option: attached to it (``-cCODE``, ``--eval=CODE``) or the next word."""
    if tok.startswith("--"):
        return tok if "=" in tok else following
    rest = tok[next(n for n, char in enumerate(tok) if n and char in fam.inline) + 1 :]
    return rest if rest and not set(rest) <= set(fam.inline) else following


def _read_interpreter(args: List[str], fam: _Family) -> tuple[str, Optional[str]]:
    """``(program, word)`` of an interpreter other than a shell."""
    i = 0
    while i < len(args):
        tok, following = args[i], args[i + 1] if i + 1 < len(args) else None
        if tok == "--":
            return _operand(following)
        if tok in STDIN_PATHS:
            return "stdin", None
        if _is_option(tok, fam):
            inline, takes_next = _read_option(tok, fam)
            if inline:
                return "inline", _inline_code(tok, fam, following)
            if fam.modules and tok.startswith("-m"):
                return "module", None
            i += 2 if takes_next else 1
        elif tok in fam.subcommands:
            i += 1
        elif tok in fam.inline_subcommands:
            return "inline", following
        else:
            return "file", tok
    return "stdin", None


def read_invocation(words: List[str], literal: FrozenSet[str] = frozenset()) -> Invocation:
    """How the interpreter at ``words[0]`` is given its program, redirections anywhere among its words."""
    rest, _moved, replaced, text = split_redirections(words, literal)
    base = _interpreter_base(rest[0]) if rest else ""
    if base in SHELL_BINARIES:
        program, word = _read_shell(rest[1:], base == "fish")
    else:
        program, word = _read_interpreter(rest[1:], _family(base))
    return Invocation(program, word, replaced, text)


def interpreter_reads_stdin(words: List[str], literal: FrozenSet[str] = frozenset()) -> bool:
    """True when the interpreter at ``words[0]`` takes its program from a standard input left as it was."""
    found = read_invocation(words, literal)
    return found.program == "stdin" and not found.replaced


def program_source(words: List[str], literal: FrozenSet[str] = frozenset()) -> Optional[str]:
    """The word the interpreter at ``words[0]`` takes its program from, or None (#23300).

    Inline code, the script operand, or what ``<`` / ``<<<`` puts on its stdin. Later words are data.
    """
    found = read_invocation(words, literal)
    return found.text if found.program == "stdin" else found.word


def _interpreter_base(word: str) -> str:
    """Basename of the interpreter ``word`` names; a head the wrapper walk left glued to more text (``node;foo``)
    resolves to its first interpreter word, so ``_family`` only ever sees a name of ``INTERPRETERS``."""
    base = os.path.basename(word)
    if base in INTERPRETERS:
        return base
    hit = first_word_in(word, INTERPRETERS)
    match = _NAME_RE.match(hit) if hit else None
    return os.path.basename(match.group()) if match else base


def raw_words(command: str) -> Iterator[tuple[str, List[bool]]]:
    """``(value, per-character "was quoted or escaped")`` per shell word of the raw line, split as ``shlex`` does."""
    cur: List[tuple[str, bool]] = []
    quote, started, i = "", False, 0
    while i <= len(command):
        ch = command[i] if i < len(command) else " "  # the sentinel space ends the last word
        if quote and i == len(command):
            break  # an unterminated quote ends the line
        if quote:
            if ch == quote:
                quote = ""
            else:
                i += quote == '"' and ch == "\\" and command[i + 1 : i + 2] in _DQ_ESCAPES
                cur.append((command[i], True))
        elif ch in "'\"":
            quote, started = ch, True
        elif ch == "\\" and i + 1 < len(command):
            started, i = True, i + 1
            cur.append((command[i], True))
        elif ch.isspace():
            if cur or started:
                yield "".join(c for c, _ in cur), [q for _, q in cur]
            cur, started = [], False
        else:
            cur.append((ch, False))
        i += 1
    if cur:  # a line that ends inside an open quote
        yield "".join(c for c, _ in cur), [q for _, q in cur]


def quoted_redirect_words(command: str) -> FrozenSet[str]:
    """Redirect-looking words whose operator characters the line quoted or escaped (``'>job.py'``, ``">"job.py``).

    Only the fd prefix and operator count: in ``>"out.txt"`` the ``>`` is bare, so it is a redirection, while in
    ``">"out.txt`` it is a file name. Quoting is read from the raw words, not searched as a substring.
    """
    found = set()
    for word, flags in raw_words(command):
        match = _REDIRECT_RE.match(word)
        if match and any(flags[: match.end("op")]):
            found.add(word)
    return frozenset(found)


def script_file_findings(tokens: List[str], unquoted_separators: bool = True, command: str = "") -> List[str]:
    """``["<interpreter> runs a file that was not inspected"]`` when the command hands a file to an interpreter."""
    head = command_args(tokens, INTERPRETERS)
    if not head:
        return []
    # ``shlex`` has dropped the quotes: a token ``|`` is a file name unless the line itself has an unquoted separator.
    ends = _LINE_END if unquoted_separators else frozenset()
    words = [strip_docker_quoting(t) for t in itertools.takewhile(lambda t: t not in ends, head)]
    base = _interpreter_base(words[0])
    if _runs_operand_file(words, _family(base), quoted_redirect_words(command)):
        return [f"{base} runs a file that was not inspected"]
    return []
