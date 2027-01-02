# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Read the API calls of one frontend file, statement by statement (#13043).

The HTTP verb and the path of a call often sit on different lines, so the text is
read as a whole and never line by line. A call is reported on the line it starts.

Every search is either one pass over the file or reads a window of fixed size
next to one call, so the cost grows with the length of the file.

The input is source whose comments are already blanked (``comment_blanking``).
"""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import List

from .models import FrontendAPICallItem

_VERBS = ("GET", "POST", "PUT", "DELETE", "PATCH")
_VERB = r"(get|post|put|delete|patch)"

#: Characters read before a path literal, and after it for the options object.
_HEAD_WINDOW = 300
_OPTIONS_WINDOW = 2000

#: The start of a call that says what it is: ``api.get`` / ``useApi().getContract`` / ``fetch``.
_CALL_RE = re.compile(
    rf"(?:api|axios|http|client|service)(?:\(\s*\))?\s*\??\.\s*{_VERB}(?:Contract)?(?![\w$])"
    r"|(?:fetchWithAuth|rawRequest|fetch)(?![\w$])",
    re.IGNORECASE,
)
#: The first argument as a literal, also when one helper wraps it: ``get(withSourceId('/api/x'))``.
_LITERAL_ARGUMENT_RE = re.compile(r"""\s*\(\s*(?P<wrapper>[\w.]{1,60}\(\s*)?['"`](?P<path>[^'"` \n]+)['"`]""")
_API_PATH_RE = re.compile(r"""['"`](/api/[^'"` \n]+)['"`]""")

#: What may stand right before a path literal. ``call('get', `` and helpers like it
#: name the verb; ``this.get(`` and a bare ``get(`` are a client's own methods; ``name(`` hands the path first.
_VERB_ARGUMENT_RE = re.compile(rf"""\(\s*(?:[\w.$]{{1,60}}\s*,\s*)?['"]{_VERB}['"]\s*,\s*$""", re.IGNORECASE)
_OWN_METHOD_RE = re.compile(rf"(?:\bthis\s*\.\s*|(?<![\w$.])){_VERB}\s*(?:<[^()]{{0,200}}>)?\s*\(\s*$", re.IGNORECASE)
_FIRST_ARGUMENT_RE = re.compile(r"[\w$>]\s*\(\s*$")

_OPTION_TOKEN_RE = re.compile(
    r"""(?P<string>'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`)"""
    r"|(?P<open>[{(\[])|(?P<close>[})\]])|(?P<comma>,)|(?P<spread>\.\.\.)|(?P<method>\bmethod\b)"
)
_OBJECT_START_RE = re.compile(r"\s*\{")
_CALL_END_RE = re.compile(r"\s*\)")
_METHOD_VALUE_RE = re.compile(r"""\s*:\s*['"`]([A-Za-z]+)['"`]\s*(?:as\s+const\s*)?(?=[,}])""")


def _past_type_arguments(content: str, start: int) -> int:
    """The index after ``<...>`` at *start*, or *start* when there is none."""
    if not content.startswith("<", start):
        return start
    depth = 0
    for index in range(start, min(len(content), start + _HEAD_WINDOW)):
        if content[index] == "<":
            depth += 1
        elif content[index] == ">" and content[index - 1] != "=":
            depth -= 1
            if depth == 0:
                return index + 1
    return start


def _is_method_key(window: str, token: re.Match) -> bool:
    """Whether *token* is the key ``method`` of an object, quoted or not."""
    if token.lastgroup != "method" and token.group() not in ("'method'", '"method"'):
        return False
    return window[: token.start()].rstrip().endswith(("{", ","))


def _object_method(window: str, start: int, default: str | None) -> str | None:
    """The verb the options object at *start* ends up with; *default* when it names none.

    The last ``method`` counts, as in the language. A spread can hold one, so the
    verb is unknown after it until a later key names it. When the end of the object
    is not found, only a verb that a key has named counts, never the default.
    """
    opening = _OBJECT_START_RE.match(window, start)
    if opening is None:
        return default if _CALL_END_RE.match(window, start) else None
    depth, verb, has_key = 1, default, False
    for token in _OPTION_TOKEN_RE.finditer(window, opening.end()):
        kind = token.lastgroup
        if kind == "open":
            depth += 1
        elif kind == "close":
            depth -= 1
            if depth == 0:
                return verb
        elif depth == 1 and kind == "spread":
            verb = None
        elif depth == 1 and _is_method_key(window, token):
            value = _METHOD_VALUE_RE.match(window, token.end())
            named = value.group(1).upper() if value else None
            verb, has_key = named if named in _VERBS else None, True
    return verb if has_key else None


def _options_method(content: str, start: int, default: str | None) -> str | None:
    """The verb from a call's second argument, read from the end of its path literal.

    *default* when the call has no second argument; None when the verb cannot be
    read, for example because the options are a variable.
    """
    window = content[start : start + _OPTIONS_WINDOW]
    depth = 0
    for token in _OPTION_TOKEN_RE.finditer(window):
        kind = token.lastgroup
        if kind == "open":
            depth += 1
        elif kind == "close":
            if depth == 0:
                return default
            depth -= 1
        elif kind == "comma" and depth == 0:
            return _object_method(window, token.end(), default)
    return None


class _SourceFile:
    """One file's text with its line starts, to build the call items."""

    def __init__(self, content: str, file_path: str) -> None:
        self.content = content
        self.file_path = file_path
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", content)]

    def line_of(self, index: int) -> int:
        return bisect_right(self.line_starts, index)

    def text_of(self, line: int, last_index: int) -> str:
        """From the start of *line* to the end of the line that holds *last_index*, cut to a window."""
        begin = self.line_starts[line - 1]
        following = self.line_of(last_index)
        stop = self.line_starts[following] if following < len(self.line_starts) else len(self.content)
        return self.content[begin : min(stop, begin + _OPTIONS_WINDOW)]

    def item(self, method: str, path: str, start: int, end: int, dynamic: bool) -> FrontendAPICallItem:
        """The call that starts at *start* and whose path literal ends at *end*."""
        line = self.line_of(start)
        return FrontendAPICallItem(
            method=method,
            path=path if path.startswith("/") else "/" + path,
            file_path=self.file_path,
            line_number=line,
            context=" ".join(self.text_of(line, end).split())[:100],
            is_dynamic=dynamic,
        )


def _named_calls(source: _SourceFile) -> tuple[List[FrontendAPICallItem], set[int]]:
    """Calls whose own name says they are calls, and where their path literals start."""
    calls: List[FrontendAPICallItem] = []
    consumed: set[int] = set()
    content = source.content
    for head in _CALL_RE.finditer(content):
        after_name = head.end()
        while after_name < len(content) and content[after_name].isspace():
            after_name += 1
        literal = _LITERAL_ARGUMENT_RE.match(content, _past_type_arguments(content, after_name))
        # A wrapped literal is taken for a path only when it is an ``/api/`` one.
        if literal is None or (literal["wrapper"] and not literal["path"].startswith("/api/")):
            continue
        path = literal["path"]
        if head.group(1):
            method = head.group(1).upper()
        else:
            is_api = path.startswith("/api/")
            # After a wrapper's own arguments, the options are not where this reads.
            method = None if literal["wrapper"] else _options_method(content, literal.end(), "GET" if is_api else None)
            # A fetch of something outside /api/ has no default verb, and counts only when it names one.
            if method is None and not is_api:
                continue
        consumed.add(literal.start("path") - 1)
        calls.append(source.item(method or "UNKNOWN", path, head.start(), literal.end(), "${" in path))
    return calls, consumed


def _verb_before(source: _SourceFile, literal: re.Match) -> tuple[str | None, int]:
    """The verb of the call a lone path literal stands in, and where that call starts."""
    offset = max(0, literal.start() - _HEAD_WINDOW)
    head = source.content[offset : literal.start()]
    for pattern in (_VERB_ARGUMENT_RE, _OWN_METHOD_RE):
        found = pattern.search(head)
        if found:
            return found.group(1).upper(), offset + found.start()
    first = _FIRST_ARGUMENT_RE.search(head)
    method = _options_method(source.content, literal.end(), None) if first else None
    return method, offset + first.start() if method else literal.start()


def parse_frontend_calls(content: str, file_path: str) -> List[FrontendAPICallItem]:
    """Every API call and ``/api/`` path literal of one comment-blanked source file.

    A path whose verb cannot be read is reported with method ``UNKNOWN``.
    """
    source = _SourceFile(content, file_path)
    calls, consumed = _named_calls(source)
    seen = {(call.path, call.line_number) for call in calls}
    for literal in _API_PATH_RE.finditer(content):
        if literal.start() in consumed:
            continue
        path = literal.group(1)
        method, start = _verb_before(source, literal)
        line = source.line_of(start)
        # Two calls on one line are two calls; a path without a verb is the one already listed.
        if method is None and (path, line) in seen:
            continue
        seen.add((path, line))
        # An unread call counts as dynamic when anything on its line is built at run time.
        scope = path if method else source.text_of(source.line_of(literal.start()), literal.end())
        dynamic = "${" in scope
        calls.append(source.item(method or "UNKNOWN", path, start, literal.end(), dynamic))
    return sorted(calls, key=lambda call: call.line_number)
