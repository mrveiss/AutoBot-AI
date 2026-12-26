# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The commands a shell line runs, as a permission rule sees them (#23920).

This reads nothing by itself: it puts together the parsers the risk check already uses --
``security.command_segments`` (separators, substitutions, comments), ``security.docker_unwrap``
(wrappers, assignments, ``find -exec``), ``security.container_cli_check`` (``sh -c``) and
``security.script_file_check`` (quote-aware words). ``su -c``, ``watch``, ``parallel`` and
``trap`` strings are read when they are simple.

A line that cannot be read is reported as such; the caller asks a person. Reading is not
running: aliases, functions defined elsewhere, variables and symlinks changed between the
check and the run are not seen.
"""

import os
import shlex
from dataclasses import dataclass, field
from typing import List, Tuple

from security.command_segments import UNTERMINATED_HEREDOC, split_command_line, split_substitutions, without_comment
from security.container_cli_check import shell_c_parts
from security.docker_unwrap import (
    SHELL_BINARIES,
    find_exec_operands,
    skip_assignments,
    unwrapped_command,
)
from security.script_file_check import raw_words

_MAX_NESTING = 8
_KEYWORDS = frozenset("if then elif else fi while until do done esac ! { } ( ) time coproc".split())
_HOME_SPELLINGS = ("${HOME}", "$HOME")


@dataclass(frozen=True)
class ParsedCommand:
    """One command: ``path`` as written, ``name`` without its directory, unquoted ``args``."""

    path: str
    name: str
    args: Tuple[str, ...]
    writes: Tuple[str, ...] = ()


@dataclass
class ParsedLine:
    """Every command found, and whether the whole line could be read."""

    commands: List[ParsedCommand] = field(default_factory=list)
    readable: bool = True
    nul: bool = False  # the line holds a NUL byte: it asks, and no path is looked up with it


def parse_shell_line(line: str, depth: int = 0, parsed: ParsedLine | None = None) -> ParsedLine:
    """The commands *line* runs, including substitutions, ``sh -c``, ``eval`` and ``find -exec``."""
    parsed = ParsedLine() if parsed is None else parsed
    if "\0" in line:
        parsed.readable, parsed.nul, line = False, True, line.replace("\0", "")
    split = split_substitutions(line)
    if depth > _MAX_NESTING or split is None:
        parsed.readable = False
        return parsed
    line, inner = split
    for text in inner:
        parse_shell_line(text, depth + 1, parsed)
    for segment, _operator in split_command_line(line):
        if segment == UNTERMINATED_HEREDOC:
            parsed.readable = False
        else:
            _read_segment(segment, depth, parsed)
    return parsed


def _read_segment(segment: str, depth: int, parsed: ParsedLine) -> None:
    text = without_comment(segment)
    try:
        shlex.split(text)
    except ValueError:  # an open quote: what the shell would run is unknown
        parsed.readable = False
        return
    words, writes = _words_and_writes(text)
    _read_command(_without_keywords(words), writes, depth, parsed)


def _words_and_writes(text: str) -> Tuple[List[str], Tuple[str, ...]]:
    """The segment's words without its redirections, and the files its ``>`` redirections write."""
    words: List[str] = []
    writes: List[str] = []
    pending = ""
    for value, quoted in raw_words(text):
        cut = next((n for n, ch in enumerate(value) if ch in "<>" and not quoted[n]), None)
        if cut is None and pending:
            writes.extend([value] if ">" in pending else [])
            pending = ""
        elif cut is None:
            words.append(value)
        else:
            head, rest = value[:cut], value[cut:]
            if head and not head.isdigit() and head != "&" and not head.startswith("{"):
                words.append(head)
            target = rest.lstrip("<>&|")
            operator = rest[: len(rest) - len(target)]
            writes.extend([target] if target and ">" in operator else [])
            pending = "" if target else operator
    return words, tuple(writes)


def _without_keywords(words: List[str]) -> List[str]:
    """The words from the command on: control-flow words, ``name()`` and ``case`` labels dropped."""
    while words:
        first = words[0]
        if first == "case":
            label = next((n for n, word in enumerate(words) if word.endswith(")")), len(words) - 1)
            words = words[label + 1 :]
        elif first == "function":
            words = words[2:]
        elif words[1:2] and words[1].startswith("()"):  # ``f () {``
            words = words[1:]
        elif first in _KEYWORDS or first.endswith(("()", "(){")) or (first.endswith(")") and "(" not in first):
            words = words[1:]
        else:
            break
    return words


def _command(words: List[str], writes: Tuple[str, ...]) -> ParsedCommand:
    path = _at_home(words[0]) if words else ""
    args = tuple(_at_home(word) for word in words[1:])
    return ParsedCommand(path, os.path.basename(path), args, writes)


def _at_home(word: str) -> str:
    """``$HOME/x`` as ``~/x``, so the home rules see it."""
    for spelling in _HOME_SPELLINGS:
        if word == spelling or word.startswith(spelling + "/"):
            return "~" + word[len(spelling) :]
    return word


def _read_command(words: List[str], writes: Tuple[str, ...], depth: int, parsed: ParsedLine) -> None:
    """Record *words* as written and behind its wrappers, then whatever it runs in turn."""
    words = skip_assignments(words)
    if not words:
        parsed.commands.extend([_command([], writes)] if writes else [])
        return
    inner = unwrapped_command(words)
    if inner is None:  # a wrapper option nobody knows: the command behind it is unknown
        parsed.readable = False
        inner = words
    outer = _command(words, writes)
    found = _command(inner, writes)
    parsed.commands.extend([outer] if found == outer else [outer, found])
    if "$" in found.path or "`" in found.path:
        parsed.readable = False
    _read_nested(found, inner, depth, parsed)


def _read_nested(found: ParsedCommand, words: List[str], depth: int, parsed: ParsedLine) -> None:
    if found.name in SHELL_BINARIES:
        parts = shell_c_parts(words)
        if parts and parts[0] is None:
            parsed.readable = False
        elif parts:
            parse_shell_line(parts[0], depth + 1, parsed)
    elif found.name == "find" and depth <= _MAX_NESTING:
        for operand in find_exec_operands(words):
            _read_command(operand, (), depth + 1, parsed)
    else:
        text = _command_string(found, parsed)
        if text:
            parse_shell_line(text, depth + 1, parsed)


def _command_string(found: ParsedCommand, parsed: ParsedLine) -> str:
    """The shell text *found* hands on, or "". One that cannot be picked out marks the line unreadable."""
    args = list(found.args)
    if found.name == "eval":
        return " ".join(args)
    if found.name in ("su", "runuser"):
        for n, word in enumerate(args):
            if word == "--command" or (word.startswith("-") and word[1:2] != "-" and word.endswith("c")):
                parsed.readable = parsed.readable and n + 1 < len(args)
                return args[n + 1] if n + 1 < len(args) else ""
            if word.startswith("--command="):
                return word.partition("=")[2]
    if found.name == "trap":
        return args[0] if len(args) > 1 and not args[0].startswith("-") else ""
    if found.name in ("watch", "parallel"):
        return _runner_string(found.name, args, parsed)
    return ""


def _runner_string(name: str, args: List[str], parsed: ParsedLine) -> str:
    """``watch CMD`` / ``parallel CMD ::: ...``; options in front, or no command, cannot be read."""
    while name == "watch" and args[:1] == ["-n"]:
        args = args[2:]
    end = next((n for n, word in enumerate(args) if word.startswith(":::")), len(args))
    if not args[:end] or args[0].startswith(("-", "{")):
        parsed.readable = False
        return ""
    return " ".join(args[:end])
