# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The GitHub REST client and its constructor are defined once (#15411).

`GitHubApi` lived inside `ci_dispatch_watchdog.py`, frozen at its #14236 size ceiling, so
the shared client could not gain a method; `ci_red_cause.py` and `release_sync_main.py`
each carried a copy of the `build_api()` that turns the environment into a client. Both
now live in `pipeline-scripts/github_api.py`.

The detector reads the syntax tree: a `class GitHubApi` or `def build_api` statement. An
import, a re-export, or prose naming them is not a definition.

The addresses of the Actions API are spelled there too, and nowhere else: a script that builds
`/repos/<repo>/actions/...` itself has written the client's call a second time. `nightly_red_issue.py`
asks through the `gh` program (`repos/...`, no leading slash) and is not a user of this client.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_CANONICAL = "pipeline-scripts/github_api.py"
_NAMES = frozenset({"GitHubApi", "build_api"})
_ACTIONS_ADDRESS = re.compile(r"/repos/\0(?:/\0)?/actions/")


def _defined_names(source: str) -> set[str]:
    """The guarded names that `source` defines as a class or function."""
    return {
        node.name
        for node in ast.walk(parse_cache.parse(source))
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in _NAMES
    }


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        ("the client class", "class GitHubApi:\n    pass\n", {"GitHubApi"}),
        ("a constructor copy", "def build_api():\n    return 1\n", {"build_api"}),
        ("both", "class GitHubApi: ...\ndef build_api(): ...\n", {"GitHubApi", "build_api"}),
        ("an import", "from github_api import GitHubApi, build_api\n", set()),
        ("a call and an annotation", "def f(api: GitHubApi):\n    return build_api()\n", set()),
        ("a comment", "# class GitHubApi:\n# def build_api():\nx = 1\n", set()),
        ("a similarly named function", "def build_api_key(): ...\n", set()),
    ],
)
def test_the_matcher_tells_a_definition_from_a_use(label: str, source: str, expected: set[str]) -> None:
    assert _defined_names(source) == expected, label


def _actions_addresses(source: str) -> int:
    """How many f-strings in `source` build the address of an Actions API call."""
    found = 0
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, ast.JoinedStr):
            pieces = [p.value if isinstance(p, ast.Constant) else "\0" for p in node.values]
            found += bool(_ACTIONS_ADDRESS.match("".join(pieces)))
    return found


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        ("the runs of a workflow", 'x = f"/repos/{repo}/actions/workflows/{file}/runs?per_page=1"\n', 1),
        ("one job", 'x = f"/repos/{api.repository}/actions/jobs/{job}"\n', 1),
        ("owner and name apart", 'x = f"/repos/{owner}/{name}/actions/runs/{run}/cancel"\n', 1),
        ("the gh program's spelling", 'x = f"repos/{repo}/actions/runs/{run}/jobs"\n', 0),
        ("the web page of a run", 'x = f"{server}/{repo}/actions/runs/{run}"\n', 0),
        ("another call", 'x = f"/repos/{repo}/pulls/{number}"\n', 0),
        ("prose", '"""GET /repos/{repo}/actions/jobs/{id}"""\n', 0),
    ],
)
def test_the_matcher_tells_an_actions_address_from_others(label: str, source: str, expected: int) -> None:
    assert _actions_addresses(source) == expected, label


def _is_source_python(rel: str) -> bool:
    return rel.endswith(".py") and not (
        is_test_filename(rel, include_js=False, include_conftest=False) or "/tests/" in rel
    )


def _source_population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, "pipeline-scripts", "scripts")
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if _is_source_python(rel)]


REACH = declare(
    "github-api-single-module",
    discover=_source_population,
    what="non-test python source",
    roots=("pipeline-scripts", "scripts"),
    growth=20,
)


@functools.lru_cache(maxsize=1)
def _definers() -> dict[str, tuple[str, ...]]:
    found: dict[str, list[str]] = {}
    for rel in REACH.examined(repo_root()):
        source = (repo_root() / rel).read_text(encoding="utf-8")
        if not any(name in source for name in _NAMES):
            continue
        for name in _defined_names(source):
            found.setdefault(name, []).append(rel)
    return {name: tuple(paths) for name, paths in found.items()}


def test_the_canonical_module_defines_both() -> None:
    assert set(_definers()) == _NAMES, f"nothing defines {sorted(_NAMES - set(_definers()))}: the scan is blind"


@pytest.mark.parametrize("name", sorted(_NAMES))
def test_each_name_is_defined_only_in_the_canonical_module(name: str) -> None:
    assert _definers().get(name) == (_CANONICAL,), (
        f"#15411: {name} is defined in {list(_definers().get(name, ()))}; it lives once in {_CANONICAL}. "
        "Import it instead of copying it."
    )


def test_only_the_client_module_spells_an_actions_address() -> None:
    sources = {rel: (repo_root() / rel).read_text(encoding="utf-8") for rel in REACH.examined(repo_root())}
    spelled = sorted(rel for rel, source in sources.items() if "/actions/" in source and _actions_addresses(source))
    assert spelled == [_CANONICAL], (
        f"#15411: {spelled} build an Actions API address; use a method of GitHubApi, or workflow_path, "
        f"workflow_runs_path or run_jobs_path from {_CANONICAL}"
    )
