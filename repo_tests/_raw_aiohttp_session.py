# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AST detector for raw ``aiohttp.ClientSession(...)`` constructions (#12979).

Separate from the guard that consumes it, deliberately. A detector that holds
its own corpus invites the fix that makes the test pass; split, editing the
matcher and editing what it must catch are two files in one diff
(``MEASUREMENT_DISCIPLINE.md``, "a detector built from what was found inherits
its vocabulary").

**Why AST and not grep.** The string ``aiohttp.ClientSession(`` appears in this
repository in docstrings, emitted log strings and a code-generator replacement
template as well as in code. Measured on ``origin/main`` at ``0a4cffced``:
``git grep -c`` over tracked ``*.py`` reads **115** occurrences in **70**
files, while this walker reads **99** constructions in **61** files. The 16
extra are prose. A text guard set from the larger number buys silent slack for
sixteen future raw sessions, and a text guard is *satisfied* by a comment
carrying the same string — which is the specific failure this module exists
not to have.

Nothing here reads the repository or decides anything. The questions a caller
asks are kept apart on purpose:

- :func:`client_session_sites` takes **source text** and returns the sites in
  it, so it can be handed a fixture that is not in the tree.
- :func:`has_reason` takes **source text** and a line number and says whether
  the construction there states why it is raw.
- :func:`scan_paths` takes a root and an explicit file list, so the population
  being swept is the caller's declared decision rather than a glob buried here.
"""

from __future__ import annotations

import ast
import functools
import re
from typing import NamedTuple

from repo_tests._egress_default import scan_sources

from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import code_lines

__all__ = ["Site", "client_session_sites", "has_reason", "scan_paths"]

#: ``# raw-session: <why the pooled client cannot serve this one>``
_REASON = re.compile(r"#\s*raw-session:\s*\S")


class Site(NamedTuple):
    """One ``ClientSession(...)`` construction.

    Attributes
    ----------
    lineno:
        1-based line of the call expression.
    bound:
        ``True`` when the call is **not** the direct operand of an
        ``async with`` item — i.e. the session is stored (``self._session =
        aiohttp.ClientSession(...)``) and therefore outlives the statement.
        ``False`` is the per-request shape ``async with
        aiohttp.ClientSession() as s:`` that #12979 is about. This is a
        structural fact, not a judgement: a stored session may still be a
        defect, but it is never the per-request defect.
    keywords:
        Keyword argument names passed to the call, in source order (a ``**``
        splat reads as ``"**"``). The one that matters is ``connector`` — an SSRF-pinned or custom-TLS connector
        is a *session*-level object the pooled client cannot accept per
        request, so those sites cannot be converted without reopening #12278.
    """

    lineno: int
    bound: bool
    keywords: tuple[str, ...]


def _with_operands(tree: ast.AST) -> set[int]:
    """``id()`` of every expression used directly as a ``with``-item operand."""
    operands: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                operands.add(id(item.context_expr))
    return operands


def _is_client_session_call(func: ast.expr) -> bool:
    """True for ``<anything>.ClientSession`` and for a bare ``ClientSession``.

    Deliberately NOT keyed on the receiver being the name ``aiohttp``. The
    alias is free (``import aiohttp as http``), the symbol is importable
    directly (``from aiohttp import ClientSession``), and a matcher that
    enumerates the spellings already in the tree reports a confident zero over
    every spelling nobody thought of. The cost of the wider net is that a
    same-named class from another library would be counted; no such class is
    constructed anywhere in this tree, and over-counting produces a red that
    names its file, which is the cheap direction to be wrong in.
    """
    if isinstance(func, ast.Attribute):
        return func.attr == "ClientSession"
    return isinstance(func, ast.Name) and func.id == "ClientSession"


def client_session_sites(source: str) -> tuple[Site, ...]:
    """Every ``ClientSession(...)`` construction in *source*.

    Raises ``SyntaxError`` rather than returning ``()`` for unparsable source:
    an empty result from a parser that choked is indistinguishable from a
    clean file, and the caller must be the one to decide what that means.
    """
    tree = parse_cache.parse(source)
    operands = _with_operands(tree)
    sites = [
        Site(
            lineno=node.lineno,
            bound=id(node) not in operands,
            keywords=tuple(kw.arg or "**" for kw in node.keywords),
        )
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _is_client_session_call(node.func)
    ]
    return tuple(sorted(sites))


def has_reason(source: str, lineno: int) -> bool:
    """True when line *lineno*, or the comment block directly above it, states a ``raw-session:`` reason."""
    lines = source.splitlines()
    if _REASON.search(lines[lineno - 1]):
        return True
    code = {line.lineno for line in code_lines(source, name="source.py")}
    above = lineno - 1
    while above >= 1 and above not in code:
        if _REASON.search(lines[above - 1]):
            return True
        above -= 1
    return False


def _mentions_client_session(text: str) -> bool:
    """A pure speed gate on the symbol name, not a matcher: anything it skips cannot contain a call to something
    spelled ClientSession."""
    return "ClientSession" in text


#: Map each repo-relative path in *relative_paths* that has sites to them. Files that fail to parse are reported
#: with an empty tuple under a key suffixed ``" (UNPARSED)"`` so a parse failure can never be read as a clean file.
scan_paths = functools.partial(scan_sources, may_match=_mentions_client_session, sites_of=client_session_sites)
