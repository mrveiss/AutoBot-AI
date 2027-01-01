# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A service URL is built by ``autobot_shared/service_url.py`` or an SSOT property (#22153).

Counts the URL schemes written at a call site, per file, over every tracked ``.py``, ``.ts``,
``.js`` and ``.vue`` production file. The counts in ``_service_url_baseline_22153`` are exact and
only go down. An address that is not one of our services (an external site, text a person typed, a
program that ships without ``autobot_shared``) is listed there in ``EXEMPT`` by file and function,
with its reason: nothing is recognised by guessing.

Detected: ``http``, ``https``, ``ws`` and ``wss`` followed by an interpolation (f-string,
``${...}``, ``%s``, ``str.format``) or by string addition.

NOT detected: a scheme held in a variable (``f"{scheme}://..."``), ``urljoin``, ``"".join``, a
complete literal URL with no interpolated part, and shell, YAML or Jinja files. Docstrings and
comments are not counted. Test files and test directories are not scanned.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests._service_url_baseline_22153 import BASELINE, EXEMPT

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import code_lines
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

PATTERNS = ("*.py", "*.ts", "*.js", "*.vue")
#: 7001 of 14164 tracked code files (0.49) are scanned, the rest are tests; 0.4 leaves room for more tests.
MIN_FRACTION = 0.4
SKIP_PARTS = {"node_modules", "tests", "__tests__", "__mocks__", "e2e", "dist", "repo_tests"}
SCHEME = r"(?:https?|wss?)://\[?"
PY_TRAILING = re.compile(SCHEME + r"$")
PY_TEMPLATE = re.compile(SCHEME + r"(?:\{|%s|%\()")
TEXT = re.compile(SCHEME + r"(?:\$\{|\{|%s|[\"'`]\s*\+)")
#: The name of the function a script line sits in: the nearest declaration above it.
DECLARATION = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)"
    r"|^\s*(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s*)?\("
    r"|^\s*const\s+\{\s*execute:\s*(\w+)"
    r"|^\s*(?:async\s+)?(?!if\b|for\b|while\b|switch\b|catch\b)(\w+)\s*\([^()]*\)\s*(?::[^{=]+)?\{\s*$"
)


def _is_scanned(rel: str) -> bool:
    *parts, name = rel.split("/")
    is_test = is_test_filename(name) or ".test." in name or ".spec." in name
    return not (SKIP_PARTS & set(parts) or is_test)


def _tracked(root: Path) -> list[str]:
    try:
        return tracked_paths(root, *PATTERNS)
    except EmptyEnumeration:
        return []


def _source_population(root: Path) -> list[str]:
    return [rel for rel in _tracked(root) if _is_scanned(rel)]


REACH = declare(
    "service-url-one-home-22153",
    discover=_source_population,
    reference=lambda root: len(_tracked(root)),
    min_fraction=MIN_FRACTION,
    what="production code files",
)


class _PythonSites(ast.NodeVisitor):
    """The enclosing function of each scheme literal of one module."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.found: list[str] = []

    def _hit(self) -> None:
        self.found.append(".".join(self.names) or "<module>")

    def _scope(self, node: ast.AST) -> None:
        self.names.append(node.name)
        self.generic_visit(node)
        self.names.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scope

    def visit_Expr(self, node: ast.Expr) -> None:
        if not isinstance(node.value, ast.Constant):  # a bare string is a docstring
            self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        for index, part in enumerate(node.values):
            if not isinstance(part, ast.Constant):
                self.visit(part)
                continue
            interpolated = index + 1 < len(node.values) and PY_TRAILING.search(part.value)
            if interpolated or PY_TEMPLATE.search(part.value):
                self._hit()

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and PY_TEMPLATE.search(node.value):
            self._hit()

    def visit_BinOp(self, node: ast.BinOp) -> None:
        left = node.left
        while isinstance(left, ast.BinOp) and isinstance(left.op, ast.Add):
            left = left.right
        if isinstance(node.op, ast.Add) and isinstance(left, ast.Constant) and isinstance(left.value, str):
            if PY_TRAILING.search(left.value):
                self._hit()
        self.generic_visit(node)


def _script_sites(text: str, name: str) -> list[str]:
    found, function = [], "<module>"
    for line in code_lines(text, name=name):
        declared = DECLARATION.match(line.text)
        if declared:
            function = next(group for group in declared.groups() if group)
        found += [function] * len(TEXT.findall(line.text))
    return found


def scheme_sites(text: str, name: str) -> list[str]:
    """The function of every scheme literal in *text*, one entry per literal."""
    if not name.endswith(".py"):
        return _script_sites(text, name)
    visitor = _PythonSites()
    visitor.visit(parse_cache.parse(text))
    return visitor.found


def counts_beyond_exemptions(sites: dict[str, list[str]], exempt: dict) -> tuple[dict[str, int], list[str]]:
    """``(literals per file that no exemption covers, exemptions that no longer match their count)``."""
    found = Counter((rel, function) for rel, functions in sites.items() for function in functions)
    stale = [f"{rel} {function}" for (rel, function), (count, _) in exempt.items() if found[rel, function] != count]
    remaining: Counter = Counter()
    for (rel, function), count in found.items():
        if (rel, function) not in exempt:
            remaining[rel] += count
    return dict(remaining), stale


def test_the_scheme_literals_are_exactly_the_baseline() -> None:
    root = repo_root()
    population = REACH.examined(root)
    assert population, "no production code file was found: the sweep measured nothing"
    sites = {}
    for rel in population:
        found = scheme_sites((root / rel).read_text(encoding="utf-8", errors="replace"), rel)
        if found:
            sites[rel] = found
    remaining, stale = counts_beyond_exemptions(sites, EXEMPT)
    assert not stale, f"EXEMPT entries that no longer match their count: {sorted(stale)}"
    changed = {
        rel: (BASELINE.get(rel, 0), remaining.get(rel, 0))
        for rel in sorted(BASELINE.keys() | remaining.keys())
        if BASELINE.get(rel, 0) != remaining.get(rel, 0)
    }
    assert not changed, (
        "scheme literals differ from the baseline as {file: (recorded, found)}. A new one: use "
        "autobot_shared.service_url.service_url or a config.*_url property. A removed one: lower "
        f"the baseline.\n{changed}"
    )


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a.py", 'def f(h):\n    return f"http://{h}/health"\n'),
        ("a.py", 'def f(h, p):\n    return f"wss://{h}:{p}"\n'),
        ("a.py", 'def f(h):\n    return "http://" + h\n'),
        ("a.py", 'def f(h):\n    return "https://{}:1".format(h)\n'),
        ("a.py", 'def f(h):\n    return "https://%s" % h\n'),
        ("a.ts", "function f(h: string) {\n  return `http://${h}`\n}\n"),
        ("a.ts", "function f(h: string) {\n  return 'ws://' + h\n}\n"),
    ],
)
def test_control_a_new_literal_is_counted_and_fails_the_baseline(name: str, source: str) -> None:
    sites = scheme_sites(source, name)
    assert sites == ["f"]
    remaining, _ = counts_beyond_exemptions({name: sites}, {})
    assert remaining == {name: 1}


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a.py", '"""Reads ``http://{host}``."""\n# f"http://{host}"\n'),
        ("a.py", "def f(h, p):\n    return service_url(h, p)\n"),
        ("a.py", 'def f(url):\n    return url.startswith("http://")\n'),
        ("a.ts", "// `http://${host}`\nconst base = '/api'\n"),
    ],
)
def test_control_text_the_helper_and_a_scheme_test_are_not_counted(name: str, source: str) -> None:
    assert scheme_sites(source, name) == []


def test_an_exemption_covers_its_own_function_only_and_goes_stale() -> None:
    sites = {"a.py": ["typed", "dialed"]}
    remaining, stale = counts_beyond_exemptions(sites, {("a.py", "typed"): (1, "typed text")})
    assert (remaining, stale) == ({"a.py": 1}, [])
    assert counts_beyond_exemptions({}, {("a.py", "typed"): (1, "typed text")})[1] == ["a.py typed"]
