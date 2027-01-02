# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The built-in patterns of the development speed-up analyses (#24409).

Each is matched over a whole file with ``^``/``$`` per line, and a repetition that can cross lines is
bounded. They are heuristics: a match inside a one-line string literal counts.
"""

import re
from dataclasses import dataclass

from agents.npu_code_search_scan import ScanPattern


def _pattern(regex: str, language: str | None = "python", max_hits: int = 50, code_only: bool = False) -> ScanPattern:
    return ScanPattern(re.compile(regex, re.MULTILINE), language, max_hits, code_only)


@dataclass(frozen=True)
class NamedPattern:
    """A built-in pattern and what to say about its matches."""

    name: str
    scan: ScanPattern
    suggestion: str = ""


#: The pattern whose matches are the high-priority items.
TODO_PATTERN_NAME = "TODO/FIXME Comments"

ANTI_PATTERNS = (
    NamedPattern(
        "Exception Handling Anti-pattern",  # an except whose body starts with pass
        _pattern(r"^[ \t]*except\b[^\n:]{0,200}:(?:[ \t]*(?:#[^\n]*)?\n){0,200}[ \t]*pass\b"),
        "Consider logging exceptions or handling them specifically",
    ),
    NamedPattern(
        TODO_PATTERN_NAME,  # only in a comment
        _pattern(  # after a line's first comment marker, or on a block comment's continuation line
            r"^(?:[ \t]*\*|(?:[^\n#/<]|/(?![/*])|<(?!!--))*+(?:#|//|/\*|<!--))[^\n]{0,200}?\b(?:TODO|FIXME|HACK|XXX)\b",
            language=None,
        ),
        "Address technical debt items",
    ),
    NamedPattern(
        "Hardcoded Values",
        _pattern(r"\b(?:localhost|127\.0\.0\.1|8080|3000|5432)\b", language=None),
        "Move to configuration files",
    ),
    NamedPattern(
        "Long Parameter Lists",  # 50 characters or more between the parentheses, over one line or several
        _pattern(r"^[ \t]*(?:async[ \t]+)?def[ \t]+\w+[ \t]*\([^)]{50,2000}\)"),
        "Consider using dataclasses or configuration objects",
    ),
    NamedPattern(
        "Deep Nesting",  # a block opened four or more levels in
        _pattern(
            r"^(?=\t{4}|[ \t]{16})[ \t]++(?:async[ \t]+)?(?:if|for|while|with|try)\b[^\n]{0,200}:[ \t]*(?:#[^\n]*)?$",
            code_only=True,
        ),
        "Consider extracting functions to reduce complexity",
    ),
    NamedPattern(
        "Star Imports",
        _pattern(r"^[ \t]*from[ \t]+[\w.]+[ \t]+import[ \t]+\*", code_only=True),
        "Use explicit imports instead of star imports",
    ),
)

DEAD_CODE_PATTERNS = (
    NamedPattern(
        "Code after return",  # the next statement at the same indentation as the return
        _pattern(r"^([ \t]+)return\b[^\n]*\n(?:[ \t]*(?:#[^\n]*)?\n){0,200}\1(?P<at>\w)", code_only=True),
    ),
    NamedPattern(
        "Unreachable except clause",  # after `except Exception`, unless it catches more than Exception
        _pattern(
            r"^([ \t]*)except[ \t]+Exception\b[^\n]*\n(?:(?:\1[ \t]+[^ \t\n][^\n]*|[ \t]*)\n){0,200}"
            r"\1(?P<at>except)\b(?![ \t]*:)"
            r"(?![^\n:]{0,200}(?:BaseException|KeyboardInterrupt|SystemExit|GeneratorExit|CancelledError))",
            code_only=True,
        ),
    ),
    NamedPattern("Dead if conditions", _pattern(r"^[ \t]*(?:el)?if[ \t]+False[ \t]*:", code_only=True)),
)

#: Four or more operands joined by the same operator, before the condition's colon.
COMPLEX_CONDITION_PATTERNS = {
    word: _pattern(rf"^[ \t]*(?:el)?if\b(?:(?:(?!\b{word}\b)[^:]){{0,200}}\b{word}\b){{3}}", max_hits=20)
    for word in ("and", "or")
}

#: Names a framework dictates (unittest hooks, ``visit_Name``, ``do_GET``) are not naming faults.
CAMEL_CASE_FUNCTION = _pattern(
    r"^[ \t]*(?:async[ \t]+)?def[ \t]+"
    r"(?!(?:visit|do)_|(?:async)?(?:setUp|tearDown)(?:Class|Module)?\b|asyncSetUp\b|asyncTearDown\b)"
    r"_*[a-z][a-z0-9_]*[A-Z]\w*",
    code_only=True,
)

#: A def whose first statement line is not a string. A one-line ``def f(): ...`` is not looked at.
MISSING_DOCSTRING = _pattern(
    r"^[ \t]*(?:async[ \t]+)?def[ \t]+\w+[ \t]*\((?:[^()]|\((?:[^()]|\([^()]{0,200}\)){0,500}\)){0,2000}\)"
    r"[ \t]*(?:->[^\n]{0,200}?)?:[ \t]*(?:#[^\n]*)?\n"
    r"(?!(?:[ \t]*(?:#[^\n]*)?\n){0,200}[ \t]*[rRuUbB]{0,2}[\"'])",
    code_only=True,
)

IMPORT_LINE = _pattern(r"^[ \t]*(?:from|import)[ \t][^\n]*", max_hits=1000, code_only=True)
