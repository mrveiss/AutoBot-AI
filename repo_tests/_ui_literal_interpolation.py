# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The string literals an interpolation puts on the screen (#17688).

`{{ pushing ? 'Pushing...' : 'Confirm' }}` shows one of two English texts, and a scan that removes
every `{{ }}` before it looks for prose sees neither. This module reads the expression inside the
braces; `_ui_literal_scan.py` decides which of the texts are prose.

A literal is **shown** when it is what the expression can evaluate to:

* it is the whole expression, or the whole of a bracket that is not a call: `('Save')`;
* it is a branch of a conditional: after `?`, or after the `:` that belongs to that `?`;
* it is a fallback or one side of a join: after `||`, `??`, `&&` or `+`, or before `+`;
* it is what an arrow function returns: after `=>`.

It is **not** shown when it is compared (`mode === 'edit'`, `'edit' === mode`), an object's own value
(`{ style: 'clock' }`), an index, or a plain argument (`t('area.key')`, `format(x, 'short')`). The `:`
of an object and the `:` of a conditional are told apart by the open `?` in the same bracket.

A template literal is one literal. Its `${ }` holes are expressions and are read the same way, so
`${n} item${n === 1 ? '' : 's'}` is read inside out; the text outside the holes is `prose`, and the
literal as written is `text`.
"""

from __future__ import annotations

import re
from typing import NamedTuple

_QUOTES = "'\"`"
_CLOSER = {"(": ")", "[": "]", "{": "}"}
#: What stands right before a shown literal; `:` is decided by the open conditional instead.
_BEFORE = re.compile(r"(?:\?|\|\||&&|\+|=>)$")
#: A comparison right after the literal: the literal is a value to compare, not a text.
_COMPARED = re.compile(r"\s*(?:[=!]==?|\bin\b|\binstanceof\b)")
#: A bracket opened after a name, `)` or `]` holds arguments or an index.
_CALL = re.compile(r"[\w$)\]]$")


class ShownLiteral(NamedTuple):
    """One literal: offset in the expression, the literal as written, and its text without the holes."""

    offset: int
    text: str
    prose: str


class _Bracket(NamedTuple):
    """One open bracket: whether a literal that starts it is shown, and its open conditionals."""

    shows: bool
    conditionals: list[int]


def _hole_end(expr: str, start: int) -> int:
    """The index of the `}` that closes the `${` whose content starts at *start*."""
    depth, i = 1, start
    while i < len(expr):
        if expr[i] in _QUOTES:
            i = _literal_end(expr, i)[0]
            continue
        depth += {"{": 1, "}": -1}.get(expr[i], 0)
        if not depth:
            return i
        i += 1
    return len(expr)


def _literal_end(expr: str, start: int) -> tuple[int, list[tuple[int, int]]]:
    """(the index after the closing quote, the spans of the `${ }` contents) of the literal at *start*."""
    quote, i, holes = expr[start], start + 1, []
    while i < len(expr) and expr[i] != quote:
        if expr[i] == "\\":
            i += 2
        elif quote == "`" and expr.startswith("${", i):
            end = _hole_end(expr, i + 2)
            holes.append((i + 2, end))
            i = end + 1
        else:
            i += 1
    return i + 1, holes


def _without_holes(expr: str, start: int, end: int, holes: list[tuple[int, int]]) -> str:
    """The text of the literal between *start* and *end*, a space in the place of each `${ }`."""
    parts, at = [], start
    for lo, hi in holes:
        parts.append(expr[at : lo - 2])
        at = hi + 1
    return " ".join([*parts, expr[at:end]])


def _is_shown(expr: str, start: int, end: int, open_brackets: list[_Bracket], after_branch: bool) -> bool:
    """Whether the literal in `expr[start:end]` is what its place in the expression evaluates to."""
    if _COMPARED.match(expr, end):
        return False
    before = expr[:start].rstrip()
    if after_branch or _BEFORE.search(before) or re.match(r"\s*\+", expr[end:]):
        return True
    return not before or (before[-1] == "(" and open_brackets[-1].shows)


def _step(expr: str, i: int, brackets: list[_Bracket]) -> tuple[int, bool]:
    """Read one character that is not in a literal: (how far to go, whether a branch starts after it)."""
    char = expr[i]
    if char in _CLOSER:
        brackets.append(_Bracket(char == "(" and not _CALL.search(expr[:i].rstrip()), []))
    elif char in _CLOSER.values() and len(brackets) > 1:
        brackets.pop()
    elif expr.startswith(("??", "?."), i):
        return 2, False
    elif char == "?":
        brackets[-1].conditionals.append(i)
    elif char == ":" and brackets[-1].conditionals:
        brackets[-1].conditionals.pop()
        return 1, True
    return 1, False


def shown_literals(expr: str) -> list[ShownLiteral]:
    """Every literal *expr* can put on the screen, those in a template literal's holes included."""
    found: list[ShownLiteral] = []
    brackets, branch, i = [_Bracket(True, [])], False, 0
    while i < len(expr):
        if expr[i] in _QUOTES:
            end, holes = _literal_end(expr, i)
            if _is_shown(expr, i, end, brackets, branch):
                text = expr[i + 1 : end - 1]
                found.append(ShownLiteral(i, text, _without_holes(expr, i + 1, end - 1, holes)))
                for lo, hi in holes:
                    found += [hit._replace(offset=lo + hit.offset) for hit in shown_literals(expr[lo:hi])]
            i, branch = end, False
        else:
            branch = branch and expr[i].isspace()
            step, starts = _step(expr, i, brackets)
            i, branch = i + step, branch or starts
    return found
