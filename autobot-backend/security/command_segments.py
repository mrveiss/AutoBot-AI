# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Split a shell command line into the commands it runs (#19462).

Risk assessment and learned auto-approve rules must judge every command a line
runs, not only the first one: ``cat x | sh`` is two commands, and naming it by
``cat`` alone rated it SAFE. This is the one splitter both use.

Separators are recognised outside quotes only: ``;``, ``&&``, ``||``, ``|``,
``|&``, ``&`` and newline. A ``&`` or ``|`` that belongs to a redirection
(``2>&1``, ``&>``, ``<&``, ``>|``) is not a separator. Command substitution is
not parsed here; ``security.command_patterns`` forbids it outright.

An unterminated quote never makes the scanner give up: separators before the
quote still split, and the rest of the line stays in the last segment, so a
trailing stray quote cannot hide the commands ahead of it.

A here-doc body (``<<WORD`` / ``<<-WORD`` with any quoting of ``WORD``) is data,
not shell: it is skipped from the end of its line to its terminator line, so an
apostrophe in the body cannot hide the commands after the terminator. A body
that never reaches its terminator line ends the split with ``UNTERMINATED_HEREDOC``,
which the risk check rates FORBIDDEN. That fails closed: the alternative, skipping to
the end as bash does, would trust this parser's reading of ``WORD`` -- a misread
delimiter would then hide every command after the real terminator. (``cat <<E``
with no line after it has no body to hide anything, so it splits normally.) A here-string
(``<<<``) is one ordinary word and is not a here-doc.
"""

from __future__ import annotations

import re
from typing import AbstractSet, Callable, FrozenSet, List, Optional, Tuple

#: Longest first, so ``&&`` is never read as two ``&``.
_OPERATORS = ("&&", "||", "|&", ";", "|", "&", "\n")

#: The segment standing for the rest of a line whose here-doc has no terminator.
UNTERMINATED_HEREDOC = "<<here-doc-without-terminator>>"

#: Characters that end a here-doc's delimiter word when unquoted.
_WORD_END = " \t\n;&|<>()"

#: A pending here-doc: delimiter (``None`` if unreadable), ``<<-`` strips tabs, delimiter quoted.
_HereDoc = Tuple[Optional[str], bool, bool]

PIPES = frozenset({"|", "|&"})


def _operator_at(command: str, i: int) -> str:
    """The separator starting at ``command[i]`` outside quotes, or ``""``."""
    prev = command[i - 1] if i > 0 else ""
    nxt = command[i + 1] if i + 1 < len(command) else ""
    for op in _OPERATORS:
        if not command.startswith(op, i):
            continue
        if op == "&" and (prev in ("<", ">") or nxt == ">"):
            return ""  # 2>&1, <&3, &>file: a redirection, not a separator
        if op == "|" and prev == ">":
            return ""  # >|file: clobbering redirection
        return op
    return ""


def _quoted_end(command: str, i: int, escapes: bool = False) -> int:
    """Index just past the quoted run opening at ``command[i]`` (or the end).

    ``escapes``: a backslash escapes inside it -- always for ``"``, and for
    ``'`` only in ANSI-C ``$'...'``, where ``\\'`` does not close the string.
    """
    quote = command[i]
    j = i + 1
    while j < len(command):
        if (quote == '"' or escapes) and command[j] == "\\":
            j += 2
            continue
        if command[j] == quote:
            return j + 1
        j += 1
    return len(command)


def _skip_literal(command: str, i: int) -> int | None:
    """Index past a quote, an escape or a comment at ``command[i]``; else ``None``.

    A comment runs to the newline, which is left to split: a quote inside a
    comment is not a quote to the shell, so ``ls #'`` + newline + ``sh`` runs ``sh``.
    """
    ch = command[i]
    if command.startswith("<<<", i):
        return i + 3  # a here-string: the word after it is ordinary shell text
    if ch == "$" and command.startswith("$'", i):
        return _quoted_end(command, i + 1, escapes=True)
    if ch in "'\"":
        return _quoted_end(command, i)
    if ch == "\\":
        return i + 2
    if ch == "#" and (i == 0 or command[i - 1] in " \t\n;&|()"):
        newline = command.find("\n", i)
        return len(command) if newline == -1 else newline
    return None


def split_command_line(command: str, unwrap: bool = True) -> List[Tuple[str, str]]:
    """``(segment, operator_after_it)`` pairs; the last operator is ``""``.

    Empty segments (``ls;``, ``a;;b``) are dropped, keeping the operator of the
    segment before them. Here-doc bodies are skipped (see the module docstring).
    ``unwrap=False`` keeps the grouping words, for :func:`piped_segments`.
    """
    command = join_continuations(command)
    pairs: List[Tuple[str, str]] = []
    heredocs: List[_HereDoc] = []
    start = i = 0
    while 0 <= i < len(command):
        skipped = _skip_literal(command, i)
        if skipped is not None:
            i = skipped
        elif command.startswith("<<", i):
            i = _read_heredoc(command, i + 2, heredocs)
        elif op := _operator_at(command, i):
            _append(pairs, command[start:i], op, unwrap)
            start = i = _past_bodies(command, i, heredocs) if op == "\n" and heredocs else i + len(op)
        else:
            i += 1
    if start < 0:  # a here-doc body never reached its terminator: fail closed (module docstring)
        pairs.append((UNTERMINATED_HEREDOC, ""))
    else:
        _append(pairs, command[start:], "", unwrap)
    return pairs


def _read_heredoc(command: str, j: int, heredocs: List[_HereDoc]) -> int:
    """Record the here-doc whose ``<<`` ends at ``command[j]``; index past its word."""
    strip_tabs = command.startswith("-", j)
    j += strip_tabs
    while j < len(command) and command[j] in " \t":
        j += 1
    end, delimiter = _heredoc_word(command, j)
    quoted = any(ch in "'\"\\" for ch in command[j:end])
    heredocs.append((delimiter or None, strip_tabs, quoted))  # `<<` with no word never terminates
    return end


def _heredoc_word(command: str, j: int) -> Tuple[int, str]:
    """The delimiter word at ``command[j]`` with its quotes removed, as bash compares it."""
    word: List[str] = []
    while j < len(command) and command[j] not in _WORD_END:
        if command[j] in "'\"":
            close = _quoted_end(command, j)
            word.append(command[j + 1 : close - 1])
            j = close
        elif command[j] == "\\":
            word.append(command[j + 1 : j + 2])
            j += 2
        else:
            word.append(command[j])
            j += 1
    return j, "".join(word)


def _past_bodies(command: str, newline: int, heredocs: List[_HereDoc]) -> int:
    """Index of the newline ending the last pending terminator line, ``-1`` if one is missing.

    ``newline`` ends the line that opened them; bodies follow in order.
    """
    pos = newline
    for delimiter, strip_tabs, _quoted in heredocs:
        while True:
            if pos >= len(command):
                return -1
            line_end = command.find("\n", pos + 1)
            line_end = len(command) if line_end == -1 else line_end
            line = command[pos + 1 : line_end]
            pos = line_end
            if delimiter is not None and (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
    heredocs.clear()
    return pos


class _Reader:
    """Where the shell joins lines and expands substitutions: not in ``'...'``, comments or quoted bodies."""

    def __init__(self, command: str) -> None:
        self.command = command
        self.in_double = False
        self.body_end = 0  # inside an unquoted here-doc body below this index: quotes there are text
        self.heredocs: List[_HereDoc] = []

    def literal(self, i: int) -> bool:
        return self.in_double or i < self.body_end

    def skip(self, i: int) -> Optional[int]:
        """Index past what starts at ``command[i]`` and is passed over whole, else ``None``."""
        command, ch = self.command, self.command[i]
        if ch == "\\":
            return i + 2
        if ch == "\n" and self.heredocs and i >= self.body_end:
            return self._enter_body(i)
        if i < self.body_end:
            return None
        if ch == '"':
            self.in_double = not self.in_double
            return i + 1
        if self.in_double:
            return None
        if ch == "'":
            return _quoted_end(command, i, escapes=i > 0 and command[i - 1] == "$")
        if command.startswith("<<", i):
            return i + 3 if command.startswith("<<<", i) else _read_heredoc(command, i + 2, self.heredocs)
        return _skip_literal(command, i) if ch == "#" else None

    def _enter_body(self, newline: int) -> Optional[int]:
        heredoc = self.heredocs.pop(0)
        end = _past_bodies(self.command, newline, [heredoc])
        if end < 0:  # no terminator: the splitter rates that; here the rest is read as code
            self.heredocs.clear()
            return None
        if heredoc[2]:
            return end
        self.body_end = end
        return None


def join_continuations(command: str) -> str:
    """``command`` with each backslash-newline removed wherever the shell removes it."""
    if "\\\n" not in command:
        return command
    reader, kept, done, i = _Reader(command), [], 0, 0
    while i < len(command):
        if command.startswith("\\\n", i):
            kept.append(command[done:i])
            done = i = i + 2
            continue
        skipped = reader.skip(i)
        i = i + 1 if skipped is None else skipped
    return "".join(kept) + command[done:]


#: Openers that wrap a command without being it: ``(cmd)``, ``{ cmd; }``, ``! cmd``.
_LEADING_WRAPPERS = ("(", "{", "!")

#: The options bash's ``time`` keyword takes before the command it times.
_TIME_OPTIONS = frozenset({"-p", "--"})


def _unwrapped(segment: str) -> str:
    """``segment`` without the grouping and prefix words around its command."""
    segment = segment.strip()
    while True:
        wrapper = next((w for w in _LEADING_WRAPPERS if segment.startswith(w)), None)
        inner = _past_time(segment) if wrapper is None else segment[len(wrapper) :].lstrip()
        if inner == segment:
            break
        segment = inner
    return _without_redirected_closers(_without_unbalanced_closers(segment))


def _past_time(segment: str) -> str:
    """``time -p -- cmd`` → ``cmd``; ``segment`` itself unless ``time`` wraps a command."""
    words = segment.split(None, 1)
    if len(words) < 2 or words[0] != "time":
        return segment
    while len(words) == 2 and words[0] in _TIME_OPTIONS | {"time"}:
        segment, words = words[1], words[1].split(None, 1)
    return segment


_OPERATOR = r"(?:<<<|<<|<>|>>|>\||>&|<&|>|<)"
_TARGET = r"""(?:"(?:[^"\\]|\\[\s\S])*"|'[^']*'|\\[\s\S]|[^\s<>&|()'"\\])+"""
_REDIRECTION = rf"{_OPERATOR}\s*{_TARGET}"
_FILE_NUMBER = r"(?:\d*|\{\w+\}|&)"
#: Nothing but redirections and a comment: what may follow the ``)`` that closes a subshell. Digits right after a
#: word belong to it (``>a2>b`` writes ``a2``), so every character is read one way and the time stays linear.
_REDIRECTIONS_ONLY = re.compile(
    rf"\s*{_FILE_NUMBER}{_REDIRECTION}(?:(?:\s+{_FILE_NUMBER}|&)?{_REDIRECTION})*\s*(?:(?<=\s)#.*)?"
)


def _without_redirected_closers(segment: str) -> str:
    """``reboot) 2>&1`` -> ``reboot 2>&1``: the opener is elsewhere, so the ``)`` is not part of the command."""
    kept: List[str] = []  # what follows each dropped ``)``, last first; each part is read once
    end = len(segment)
    for _ in range(segment.count(")") - segment.count("(")):
        at = segment.rfind(")", 0, end)
        after = segment[at + 1 : end]
        if not (_REDIRECTIONS_ONLY.fullmatch(after) or (kept and not after.strip())):
            break
        kept.append(after.strip())
        end = at
    if not kept:
        return segment
    return " ".join([segment[:end].rstrip(), *(part for part in reversed(kept) if part)])


def _without_unbalanced_closers(segment: str) -> str:
    """Drop trailing ``)``/``}`` left by an opener on another segment; ``<(sh)`` keeps its own."""
    excess = {closer: segment.count(closer) - segment.count(opener) for opener, closer in ("()", "{}")}
    end = len(segment)
    while end and excess.get(segment[end - 1], 0) > 0:
        end -= 1
        excess[segment[end]] -= 1
        while end and segment[end - 1].isspace():
            end -= 1
    return segment[:end]


def _append(pairs: List[Tuple[str, str]], segment: str, op: str, unwrap: bool) -> None:
    """Add a non-empty segment; an empty one passes its operator to the last."""
    segment = _unwrapped(segment) if unwrap else segment.strip()
    if segment and not segment.startswith("#"):
        pairs.append((segment, op))
    elif pairs and op and pairs[-1][1] not in PIPES:  # a newline or comment after ``|`` keeps the pipe
        pairs[-1] = (pairs[-1][0], op)


def command_segments(command: str) -> List[str]:
    """The commands ``command`` runs, in order (one entry for a plain command)."""
    return [segment for segment, _op in split_command_line(command)]


def _group_change(segment: str) -> Tuple[int, int]:
    """``(groups opened, groups closed)`` by the unquoted ``( )`` and ``{ }`` words of a segment."""
    opened, closed, i = 0, 0, 0
    while i < len(segment):
        skipped = _skip_literal(segment, i)
        if skipped is not None:
            i = skipped
            continue
        alone = (i == 0 or segment[i - 1] in " \t(") and segment[i + 1 : i + 2] in ("", " ", "\t")
        if segment[i] == "(" or (segment[i] == "{" and alone):
            opened += 1
        elif segment[i] == ")" or (segment[i] == "}" and alone):
            if opened:
                opened -= 1
            else:
                closed += 1
        i += 1
    return opened, closed


_OPENING_WORDS = frozenset({"if", "while", "until", "for", "case", "select"})
_CLOSING_WORDS = frozenset({"fi", "done", "esac"})
_KEYWORD_PREFIX = re.compile(r"^(?:(?:if|then|elif|else|while|until|do|!|time)\s+)+")


def _past_keywords(segment: str) -> str:
    """``segment`` from its command on: ``if curl x`` -> ``curl x``."""
    body = _unwrapped(segment)
    while match := _KEYWORD_PREFIX.match(body):
        body = _unwrapped(body[match.end() :])
    return body


def _compound_change(segment: str) -> Tuple[int, int]:
    """:func:`_group_change` plus the ``if`` / ``while`` ... ``fi`` / ``done`` compound commands."""
    opened, closed = _group_change(segment)
    words = segment.lstrip("({! \t").split()
    while words and words[0] in ("then", "do", "else"):
        words = words[1:]
    first = words[0] if words else ""
    return opened + (first in _OPENING_WORDS), closed + (first in _CLOSING_WORDS)


def piped_segments(command: str, facts: Callable[[str], FrozenSet]) -> List[Tuple[str, FrozenSet]]:
    """``(command, facts about everything that can reach its stdin)`` for each command of the line (#23300).

    A group or compound command feeds a pipe with everything it runs, and one that is fed by a pipe
    gives that input to every command inside it. ``facts`` is asked once per command, so a long
    pipeline costs one pass.
    """
    found: List[Tuple[str, FrozenSet]] = []
    nothing: FrozenSet = frozenset()
    groups: List[List[FrozenSet]] = [[nothing, nothing]]  # [the group's stdin, everything it ran]
    incoming: Optional[FrozenSet] = None
    for text, operator in split_command_line(command, unwrap=False):
        opened, closed = _compound_change(text)
        groups.extend([groups[-1][0] if incoming is None else incoming, nothing] for _ in range(opened))
        fed = groups[-1][0] if incoming is None else incoming
        body = _past_keywords(text)
        flowed = fed
        if body:
            found.append((body, fed))
            flowed = fed | facts(body)
        for _ in range(min(closed, len(groups) - 1)):
            flowed = groups.pop()[1] | flowed
        groups[-1][1] = groups[-1][1] | flowed
        incoming = flowed if operator in PIPES else None
    return found


def unparsed_segment_reasons(segments: List[str]) -> List[str]:
    """Why ``segments`` must be FORBIDDEN unread: a here-doc that never terminates."""
    return ["Here-doc without a terminator line (#19462)"] if UNTERMINATED_HEREDOC in segments else []


def without_comment(segment: str) -> str:
    """``segment`` cut at its comment; a ``#`` inside quotes or a word is not one."""
    i = 0
    while i < len(segment):
        skipped = _skip_literal(segment, i)
        if skipped is None:
            i += 1
        elif segment[i] == "#":
            return segment[:i]
        else:
            i = skipped
    return segment


#: What stands where a substitution was: a word whose value is not on the line.
SUBSTITUTED = "$_"


#: Finding where each expansion closes rescans the line, so a line with more of them than this is not read.
_MAX_EXPANSIONS = 100


def too_many_expansions(command: str) -> bool:
    """True when ``command`` opens more substitutions than are read; a caller refuses such a line."""
    return sum(command.count(opener) for opener in ("$(", "<(", ">(")) > _MAX_EXPANSIONS


def split_substitutions(
    command: str, mask: Callable[[str, str], str] = lambda whole, inner: SUBSTITUTED
) -> Optional[Tuple[str, List[str]]]:
    """``command`` with each ``$(...)``, backtick and ``<(...)`` replaced by :data:`SUBSTITUTED`, and their texts.

    None if one never closes or there are too many to read. Single quotes, comments and quoted here-doc
    bodies keep their text as data; double quotes and unquoted bodies still expand (#23920). Lines are joined first.
    ``mask(whole, inner)`` chooses what stands in each place.
    """
    if too_many_expansions(command):
        return None
    command = join_continuations(command)
    reader = _Reader(command)
    kept: List[str] = []
    found: List[str] = []
    i, done = 0, 0
    while i < len(command):
        ch = command[i]
        opens = command.startswith("$(", i)
        if opens and _is_arithmetic(command, i):
            i += 3
            continue
        process = not reader.literal(i) and command.startswith(("<(", ">("), i)
        if ch != "`" and not opens and not process:
            skipped = reader.skip(i)
            i = i + 1 if skipped is None else skipped
            continue
        start = i + 1 if ch == "`" else i + 2
        end = _closing(command, start, "`" if ch == "`" else ")")
        if end < 0:
            return None
        found.append(command[start:end])
        kept.append(command[done:i] + mask(command[i : end + 1], command[start:end]))
        i = done = end + 1
    return "".join(kept) + command[done:], found


def _is_arithmetic(command: str, i: int) -> bool:
    """True for ``$((...))``; ``$((cmd) )`` is a substitution holding a subshell."""
    if not command.startswith("$((", i):
        return False
    end = _closing(command, i + 2, ")")
    return end < 0 or _closing(command, i + 3, ")") == end - 1


def _closing(command: str, i: int, closer: str) -> int:
    """Index of the ``closer`` ending the substitution whose text starts at ``i``, or -1."""
    reader, depth = _Reader(command), 0
    while i < len(command):
        ch = command[i]
        if ch == "\\":
            i += 2
            continue
        if closer == ")" and (skipped := reader.skip(i)) is not None:
            i = skipped
            continue
        if not reader.in_double:
            if ch == closer and not depth:
                return i
            depth += {"(": 1, ")": -1}.get(ch, 0) if closer == ")" else 0
        i += 1
    return -1


def single_command_pattern(command: str, subcommand_tools: AbstractSet[str]) -> str:
    """Pattern for one command: ``ls -la`` → ``ls *``, ``git status x`` → ``git status *``."""
    parts = command.split()
    if not parts:
        return command
    base_cmd = parts[0]
    if len(parts) == 1:
        return base_cmd
    # Issue #326: tools with subcommands keep the subcommand in the pattern
    if base_cmd in subcommand_tools:
        return f"{base_cmd} {parts[1]} *"
    return f"{base_cmd} *"


def command_line_pattern(command: str, subcommand_tools: AbstractSet[str]) -> str:
    """Auto-approve pattern for a whole line: one pattern per segment, operators kept.

    A plain command keeps its historical pattern, so stored rules still match.
    ``cat a && sh`` → ``cat * && sh`` and ``cat a &`` → ``cat * &``, which a
    stored ``cat *`` rule cannot match. ``a`` + newline + ``b`` equals ``a; b``.
    """
    pairs = split_command_line(command)
    if not pairs:
        return command
    if pairs == [(command, "")]:
        return single_command_pattern(command, subcommand_tools)
    # A newline separates exactly as `;` does, so it renders as `;`: `npm` + newline +
    # `install x` must not collapse into the single-command pattern `npm install *`.
    rendered = ((single_command_pattern(seg, subcommand_tools), ";" if op == "\n" else op) for seg, op in pairs)
    return " ".join(f"{pattern} {op}".strip() for pattern, op in rendered)
