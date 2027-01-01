# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One result mapping for a synchronous command (#18180).

`autobot-backend/utils/command_utils.py` owns what a command's outcome looks like: decode with
`errors="replace"`, strip ANSI, `TimeoutExpired` -> `status="timeout"`, `FileNotFoundError` ->
127. The async path has always used it; `execute_command_sync` is its synchronous twin, built
from the same helpers. A function that calls `subprocess.run` and then maps the outcome into its
own dict, tuple or `CommandResult` is a second implementation of that mapping. Handing
`subprocess.run` to another call, as `asyncio.to_thread(subprocess.run, ...)` does, counts as a call.

The marker is one function that BOTH calls `subprocess.run` AND either (a) has an `except`
handler that returns a dict, a tuple or a `CommandResult(...)`, or (b) calls
`.decode(..., errors=...)`. A probe that answers a bool, `None`, `""` or a list is not a result
mapping and is not flagged: it is a plain call interpreted by its own caller.

No such function is left (#18180 AC2), so the guard keeps no list of accepted ones.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.ast_own_scope import owned_nodes
from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_CANONICAL = "autobot-backend/utils/command_utils.py"

_RESULT_NODES = (ast.Dict, ast.Tuple)


def _is_source_python(rel: str) -> bool:
    return rel.endswith(".py") and not (
        is_test_filename(rel, include_js=False, include_conftest=False) or "/tests/" in rel
    )


def _is_subprocess_run(node: ast.AST) -> bool:
    """The name `subprocess.run` itself: called on the spot or handed to a thread."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "run"
        and isinstance(node.value, ast.Name)
        and node.value.id == "subprocess"
    )


def _is_result_value(value: ast.AST | None) -> bool:
    if isinstance(value, _RESULT_NODES):
        return True
    return isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "CommandResult"


def _handler_returns_a_result(handler: ast.ExceptHandler) -> bool:
    return any(isinstance(n, ast.Return) and _is_result_value(n.value) for n in ast.walk(handler))


def _decodes_with_errors(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "decode"
        and any(kw.arg == "errors" for kw in node.keywords)
    )


def _mapping_functions(source: str) -> set[str]:
    """Names of functions that call `subprocess.run` and map the outcome into their own result."""
    found: set[str] = set()
    for fn in ast.walk(parse_cache.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        own = list(owned_nodes(fn, enter=(ast.ClassDef,)))
        if not any(_is_subprocess_run(n) for n in own):
            continue
        handlers = [n for n in own if isinstance(n, ast.ExceptHandler)]
        if any(_handler_returns_a_result(h) for h in handlers) or any(_decodes_with_errors(n) for n in own):
            found.add(fn.name)
    return found


def _source_population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, "autobot-backend")
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if _is_source_python(rel)]


REACH = declare(
    "sync-command-result-mapping-scan",
    discover=_source_population,
    what="non-test python source",
    roots=("autobot-backend",),
    growth=300,
)


@functools.lru_cache(maxsize=1)
def _sites() -> tuple[dict[str, frozenset[str]], int]:
    """Mapping functions per file, and how many files mentioning `subprocess.run` were parsed."""
    found: dict[str, frozenset[str]] = {}
    parsed = 0
    for rel in REACH.examined(repo_root()):
        source = (repo_root() / rel).read_text(encoding="utf-8")
        if "subprocess.run" not in source:
            continue
        parsed += 1
        names = _mapping_functions(source)
        if names:
            found[rel] = frozenset(names)
    return found, parsed


_DICT_MAPPING = """
import subprocess
def run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True)
        return {"status": "success", "output": r.stdout}
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}
"""
_TUPLE_MAPPING = """
import subprocess
def run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True)
        return r.returncode, r.stdout
    except OSError as e:
        return 1, str(e)
"""
_DECODE_MAPPING = """
import subprocess
def run(cmd):
    r = subprocess.run(cmd, capture_output=True)
    return r.stdout.decode("utf-8", errors="replace")
"""
_THREAD_MAPPING = """
import asyncio, subprocess
async def run(cmd):
    try:
        r = await asyncio.to_thread(subprocess.run, cmd, capture_output=True)
        return {"status": "success", "output": r.stdout}
    except FileNotFoundError:
        return {"status": "error"}
"""
_THREAD_PROBE = """
import asyncio, subprocess
async def probe(cmd):
    try:
        return (await asyncio.to_thread(subprocess.run, cmd)).returncode == 0
    except OSError:
        return False
"""
_RUN_IN_DEFAULT = """
import subprocess
def run(r=subprocess.run(["x"], capture_output=True)):
    return r.stdout.decode("utf-8", errors="replace")
"""
_PLAIN_PROBE = """
import subprocess
def probe(cmd):
    try:
        return subprocess.run(cmd, capture_output=True).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
"""
_MAPPING_WITHOUT_A_RUN = """
def run(cmd):
    try:
        return call(cmd)
    except OSError:
        return {"status": "error"}
"""
_NESTED_RUN_ONLY = """
import subprocess
def outer():
    def inner():
        return subprocess.run(["x"]).returncode
    try:
        return inner()
    except OSError:
        return {"status": "error"}
"""


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        ("a dict mapping around subprocess.run", _DICT_MAPPING, {"run"}),
        ("a tuple mapping around subprocess.run", _TUPLE_MAPPING, {"run"}),
        ("a decode with errors=", _DECODE_MAPPING, {"run"}),
        ("a dict mapping around a run in a thread", _THREAD_MAPPING, {"run"}),
        ("a bool probe in a thread", _THREAD_PROBE, set()),
        ("a run in the def's own default", _RUN_IN_DEFAULT, {"run"}),
        ("a bool probe", _PLAIN_PROBE, set()),
        ("a mapping with no subprocess.run", _MAPPING_WITHOUT_A_RUN, set()),
        ("a run in a nested function, mapping in the outer", _NESTED_RUN_ONLY, set()),
    ],
)
def test_the_matcher_tells_a_result_mapping_from_a_plain_call(label: str, source: str, expected: set[str]) -> None:
    assert _mapping_functions(source) == expected, label


def test_the_matcher_does_not_flag_the_canonical_sync_runner() -> None:
    """The runner itself calls subprocess.run and returns helper results, never its own literal."""
    source = (repo_root() / _CANONICAL).read_text(encoding="utf-8")
    assert "execute_command_sync" in source, "precondition: the canonical sync runner exists"
    assert _mapping_functions(source) == set()


def test_the_scan_is_not_vacuous() -> None:
    """Plain `subprocess.run` calls remain in many files; a scan that parses far fewer is blind."""
    _, parsed = _sites()
    assert parsed >= 15, f"parsed {parsed} files mentioning subprocess.run"


def test_no_new_hand_rolled_result_mapping() -> None:
    found, _ = _sites()
    mapped = {rel: sorted(names) for rel, names in found.items()}
    assert not mapped, (
        f"#18180: {mapped} map a subprocess.run outcome into their own dict/tuple/CommandResult. "
        f"Call `execute_command_sync` from {_CANONICAL} and read its CommandResult instead."
    )
