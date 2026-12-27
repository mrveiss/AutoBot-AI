# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Text read the way a shell would read it: pipelines of commands, quotes respected (#23751).

The text is mostly prose, so quoting never hides anything: a quote opens only at the start of a word and only when
it closes, and what stands inside a quoted string or a substitution is split again and listed as pipelines of its
own. One pass over the text for each level, to a fixed depth, so the cost grows with the length.
"""

import re
from dataclasses import dataclass, field

_TOKEN_RE = re.compile(
    r"(?P<space>[^\S\n]+|\$\{IFS\}|\$IFS(?:\$\d)?)"
    r"|(?P<newline>\n)"
    r"|(?P<pipe>\|&|\|(?!\|))"
    r"|(?P<end>\|\||&&|;|&(?!>))"
    r"|(?P<substitution>\$\(|<\()"
    r"|(?P<arrow>[-=]>|>=|<=)"
    r"|(?P<tag><(?=[A-Za-z!?]|/[A-Za-z]))"
    r"|(?P<redirect><<<|<<-?|&>>?|>&|>>|>\||>|<)"
    r"|(?P<paren>[()])"
    r"|(?P<quote>[\"'`])"
    r"|(?P<word>[^\s|;&$<>()\"'`=-]+|.)"
)
_SHELL_FENCE_RE = re.compile(r"^[ \t]{0,8}(?:```|~~~)[ \t]{0,4}(\w*)")
_SHELL_LANGUAGES = frozenset("sh bash zsh shell console terminal shellsession".split())
_PROGRAM_OPTIONS = frozenset({"-c", "-e", "-r"})
_INNER_MARKS = frozenset("|;&<>$`")
_MAX_DEPTH = 2
_PROGRAM_REACH = 2000


@dataclass
class ShellCommand:
    """One command of a pipeline."""

    words: list[str] = field(default_factory=list)
    redirects: list[tuple[str, str]] = field(default_factory=list)  # (operator, target)
    in_shell: bool = False  # inside a shell code fence
    substituted: str = ""  # ``$(``, ``<(`` or a backtick when the command stands inside one
    unread: bool = False  # stands for text with shell marks nested deeper than is followed


Pipeline = list[ShellCommand]


def split_pipelines(text: str) -> list[Pipeline]:
    """Every pipeline of *text* in order, those inside quotes and substitutions after the line that holds them."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\\\n", " ")
    return _Splitter(_without_table_rows(text), 0, "").run()


def _without_table_rows(text: str) -> str:
    rows = text.split("\n")
    return "\n".join("" if _is_table_row(row) else row for row in rows)


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) > 1 and stripped.startswith("|") and stripped.endswith("|")


def _closing_parens(text: str) -> dict[int, int]:
    opened: list[int] = []
    pairs: dict[int, int] = {}
    for match in re.finditer(r"[()]", text):
        if match[0] == "(":
            opened.append(match.start())
        elif opened:
            pairs[opened.pop()] = match.start()
    return pairs


class _Splitter:
    """One pass over one piece of text."""

    def __init__(self, text: str, depth: int, substituted: str) -> None:
        self.text, self.depth, self.substituted = text, depth, substituted
        self.pipelines: list[Pipeline] = []
        self.pipeline: Pipeline = []
        self.command = ShellCommand(substituted=substituted)
        self.word: list[str] = []
        self.operator = ""  # a redirect waiting for its target
        self.inner: list[tuple[str, str]] = []  # (text, kind) to split after this pipeline
        self.parens = _closing_parens(text)
        self.unclosed: dict[str, int] = {}
        self.piped = self.in_tag = self.in_fence = self.too_deep = False

    def run(self) -> list[Pipeline]:
        position = 0
        self._start_line(0)
        while match := _TOKEN_RE.match(self.text, position):
            position = self._take(match.lastgroup, match[0], match.start(), match.end())
        self._end_pipeline()
        return self.pipelines

    def _take(self, kind: str, mark: str, start: int, end: int) -> int:
        """Handle one token and say where the next one starts."""
        if kind == "word" or kind == "arrow":
            self.word.append(mark)
        elif kind == "space" or kind == "paren":
            self._end_word()
            if mark == ")" and not self.command.words:
                self.word.append("}")  # a group closed after ``;`` reads like ``{ …; }``
        elif kind == "newline":
            return self._newline(end)
        elif kind in ("pipe", "end"):
            self._separator(kind)
        elif kind == "substitution":
            return self._substitution(mark, start, end)
        elif kind == "quote":
            return self._quote(mark, start, end)
        else:
            self._angle(kind, mark, start)
        return end

    def _end_word(self) -> None:
        if not self.word:
            return
        word, self.word = "".join(self.word), []
        if self.operator:
            self.command.redirects.append((self.operator, word))
            self.operator = ""
        else:
            self.command.words.append(word)
        self.piped = False

    def _end_command(self) -> None:
        self._end_word()
        if self.command.words or self.command.redirects or self.operator:
            if self.operator:
                self.command.redirects.append((self.operator, ""))
            self.command.in_shell = self.in_fence
            self.pipeline.append(self.command)
        self.command, self.operator = ShellCommand(substituted=self.substituted), ""

    def _end_pipeline(self) -> None:
        self._end_command()
        if self.pipeline:
            self.pipelines.append(self.pipeline)
        self.pipeline = []
        if self.too_deep:
            self.pipelines.append([ShellCommand(unread=True)])
            self.too_deep = False
        inner, self.inner = self.inner, []
        for text, kind in inner:
            self.pipelines.extend(_Splitter(text, self.depth + 1, kind).run())

    def _separator(self, kind: str) -> None:
        if kind == "pipe":
            self._end_command()
            self.piped = True
        else:
            self._end_pipeline()
            self.piped = False

    def _newline(self, position: int) -> int:
        """A newline ends the pipeline unless a pipe is waiting for its command."""
        self._end_word()
        if self.piped:  # blank and comment lines may stand between a pipe and what it feeds
            stripped = re.compile(r"(?:[ \t]*(?:#[^\n]*)?\n)+").match(self.text, position)
            if stripped:
                return stripped.end()
        else:
            self._end_pipeline()
            self.in_tag = False
        self._start_line(position)
        return position

    def _start_line(self, position: int) -> None:
        fence = _SHELL_FENCE_RE.match(self.text[position : position + 40])
        if fence:
            self.in_fence = not self.in_fence and fence[1].lower() in _SHELL_LANGUAGES

    def _substitution(self, token: str, start: int, end: int) -> int:
        close = self.parens.get(start + 1)
        if close is None:
            self._end_word()
            return end
        inner = self.text[end:close]
        self.word.append(f"{token}{inner})")
        self._follow(inner, token, bool(_INNER_MARKS & set(inner)))
        return close + 1

    def _quote(self, quote: str, start: int, end: int) -> int:
        close = self._closing_quote(quote, start)
        if close < 0:
            self.word.append(quote)
            return end
        inner = self.text[end:close]
        self.word.append(f"`{inner}`" if quote == "`" else inner)
        marked = bool(_INNER_MARKS & set(inner))
        if marked or quote == "`":
            self._follow(inner, "`" if quote == "`" else self.substituted, marked)
        return close + 1

    def _follow(self, inner: str, kind: str, marked: bool) -> None:
        """Split *inner* too, or past the depth limit say that it was not read."""
        if self.depth < _MAX_DEPTH:
            self.inner.append((inner, kind))
        elif marked:
            self.too_deep = True

    def _closing_quote(self, quote: str, start: int) -> int:
        """The matching quote on this line (further for a ``-c`` program), or -1. An apostrophe opens nothing."""
        if quote != "`" and start and self.text[start - 1].isalnum():
            return -1
        program = bool(self.command.words) and self.command.words[-1] in _PROGRAM_OPTIONS
        if program:
            return self.text.find(quote, start + 1, start + _PROGRAM_REACH)
        if start < self.unclosed.get(quote, -1):
            return -1
        line_end = self.text.find("\n", start)
        line_end = len(self.text) if line_end < 0 else line_end
        close = self.text.find(quote, start + 1, line_end)
        if close < 0:
            self.unclosed[quote] = line_end
        return close

    def _angle(self, kind: str, mark: str, start: int) -> None:
        """A redirect, or the bracket of a markup tag."""
        if kind == "tag":
            self.in_tag = True
            self.word.append(mark)
            return
        closes_tag = mark == ">" and self.in_tag and start > 0 and not self.text[start - 1].isspace()
        self.in_tag = False
        if closes_tag:
            self._end_word()
            return
        if "".join(self.word).isdigit():
            self.word = []  # the ``2`` of ``2>``
        self._end_word()
        self.operator = mark
