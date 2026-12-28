# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``autobot_shared`` has one import route (#23161); the detectors are in ``_autobot_shared_route``."""

from __future__ import annotations

import configparser
import functools
import os
import sys
from pathlib import Path

import pytest
from repo_tests import _hang_guard
from repo_tests._autobot_shared_route import (
    bare_imports,
    directory_variables,
    is_own_module,
    path_entries,
    python_path_entries,
    shared_top_level_names,
)
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

_REPO_ROOT = repo_root()
_ROOTS = (
    ".claude",
    ".coderabbit.yaml",
    ".env",
    ".github",
    ".pre-commit",
    ".semgrep",
    "autobot-backend",
    "autobot-browser-worker",
    "autobot-frontend",
    "autobot-infrastructure",
    "autobot-monitoring",
    "autobot-npu-worker",
    "autobot-slm-backend",
    "autobot-slm-frontend",
    "autobot-tts-worker",
    "autobot_shared",
    "check-grafana-health.sh",
    "cliff.toml",
    "codecov.yml",
    "cognition_seed.yaml",
    "conftest.py",
    "data/",
    "debug/",
    "docker",
    "docker-compose",
    "docs",
    "install.sh",
    "libs",
    "main.py",
    "pipeline-scripts",
    "plugins",
    "pyproject.toml",
    "pytest.ini",
    "repo_tests",
    "run_agent.sh",
    "scripts",
    "security/",
    "site/",
    "sync-frontend.sh",
    "tools",
    "verify_causal_extractor.py",
)
_SUFFIXES = (".py", ".j2", ".service", ".yml", ".yaml", ".ini", ".toml", ".cfg", ".conf", ".sh")
#: Both Dockerfile spellings are the python path filter's own, so a change to one runs this guard.
_PATTERNS = tuple(f"*{suffix}" for suffix in _SUFFIXES) + ("**/Dockerfile*", "*.Dockerfile", "*.env*")

#: plugin_sdk is the SDK's published name: the plugin loader binds it in ``sys.modules`` to the canonical
#: package, so it is one module object, not two. Only plugins and the SDK's own tests may spell it bare.
_SDK_NAME = "plugin_sdk"
_SDK_SHIM_TEST = "autobot-backend/tests/test_plugin_sdk_shim.py"
_IMPORTS_ALLOWED = {
    ("autobot_shared/circuit_breaker_shim_identity_18554_test.py", "circuit_breaker"): (
        "imports the backend shim to prove it is the shared objects"
    ),
    ("autobot_shared/circuit_state_convergence_test.py", "circuit_breaker"): (
        "imports the backend shim to prove one CircuitState class"
    ),
}


def _sdk_name_allowed(rel: str, name: str) -> bool:
    if name != _SDK_NAME:
        return False
    sdk_test = rel.startswith("autobot_shared/plugin_sdk/") and is_test_filename(rel)
    return rel.startswith("plugins/") or sdk_test or rel == _SDK_SHIM_TEST


def _listing(root: Path, *patterns: str) -> list[str]:
    try:
        return tracked_paths(root, *patterns)
    except RuntimeError:  # an empty or broken tree: the reach floor refuses it
        return []


def _population(root: Path) -> list[str]:
    return [p for p in _listing(root, *_PATTERNS) if p.startswith(_ROOTS)]


REACH = declare(
    "autobot-shared-one-route",
    discover=_population,
    what="tracked Python, unit, task, config and shell files",
    min_fraction=0.95,
    reference=lambda root: len(_listing(root, *_PATTERNS)),
    roots=_ROOTS,
)


def _read(rel: str) -> str:
    return (_REPO_ROOT / rel).read_text(encoding="utf-8", errors="replace")


@functools.lru_cache(maxsize=1)
def _findings() -> tuple[tuple[tuple[str, int, str], ...], tuple[tuple[str, int], ...]]:
    """``(bare imports, path additions)`` over the whole population, before any allowance."""
    examined = REACH.examined(_REPO_ROOT)
    python = frozenset(p for p in examined if p.endswith(".py"))
    names = shared_top_level_names(python)
    variables = frozenset().union(*(directory_variables(_read(p)) for p in examined if p.endswith((".yml", ".yaml"))))
    imports, paths, parsed = [], [], 0
    for rel in examined:
        if not rel.endswith(".py"):
            paths += [(rel, line) for line in path_entries(_read(rel), variables)]
            parsed += 1
            continue
        try:
            tree = parse_cache.parse(_read(rel))
        except SyntaxError:
            continue
        parsed += 1
        paths += [(rel, line) for line in python_path_entries(tree)]
        for line, name in bare_imports(tree, names):
            if not is_own_module(rel, name, python, _read):
                imports.append((rel, line, name))
    REACH.completed(parsed, _REPO_ROOT)
    return tuple(imports), tuple(paths)


def test_no_shared_module_is_imported_by_its_bare_name() -> None:
    found = [
        f"{rel}:{line} imports {name}"
        for rel, line, name in _findings()[0]
        if not _sdk_name_allowed(rel, name) and (rel, name) not in _IMPORTS_ALLOWED
    ]
    assert not found, "import it as autobot_shared.<module> (#23161):\n" + "\n".join(found)


def test_nothing_puts_the_shared_directory_on_the_path() -> None:
    found = [f"{rel}:{line}" for rel, line in _findings()[1]]  # no allowance: none is needed
    assert not found, "put the PARENT of autobot_shared on the path, never the package (#23161):\n" + "\n".join(found)


def test_every_allowance_is_still_needed() -> None:
    imports, _ = _findings()
    used = {(rel, name) for rel, _, name in imports}
    assert not set(_IMPORTS_ALLOWED) - used, "stale import allowance: delete it"
    assert any(_sdk_name_allowed(rel, name) for rel, name in used), "stale plugin_sdk allowance: delete it"


def test_the_sweep_reads_the_files_that_carried_the_defect() -> None:
    examined = set(REACH.examined(_REPO_ROOT))
    roles = "autobot-slm-backend/ansible/roles"
    assert {
        "pytest.ini",
        "autobot-backend/conftest.py",
        "autobot-slm-backend/conftest.py",
        "docker/slm/Dockerfile",
        f"{roles}/backend/templates/autobot-backend.service.j2",
        f"{roles}/slm_manager/tasks/main.yml",
        "autobot-slm-backend/ansible/playbooks/setup-rbac.yml",
    } <= examined


@pytest.mark.parametrize(
    "source",
    [
        "import redis_client",
        "from retry_mechanism import RetryPolicy",
        "importlib.import_module('redis_client')",
        "mock.patch('redis_client.get_redis_client')",
    ],
)
def test_a_planted_bare_import_is_found(source: str) -> None:
    assert bare_imports(parse_cache.parse(source), frozenset({"redis_client", "retry_mechanism"}))


@pytest.mark.parametrize(
    "source",
    [
        "from autobot_shared.redis_client import x",
        "from .redis_client import x",
        "mock.patch.object(a, 'redis_client')",
    ],
)
def test_a_dotted_or_relative_import_is_not_found(source: str) -> None:
    assert not bare_imports(parse_cache.parse(source), frozenset({"redis_client"}))


@pytest.mark.parametrize(
    "rel, allowed",
    [
        ("plugins/core-plugins/x/main.py", True),
        ("autobot_shared/plugin_sdk/loader_test.py", True),
        (_SDK_SHIM_TEST, True),
        ("autobot_shared/plugin_sdk/loader.py", False),
        ("autobot-backend/services/x.py", False),
    ],
)
def test_the_sdk_name_is_allowed_only_to_plugins_and_sdk_tests(rel: str, allowed: bool) -> None:
    assert _sdk_name_allowed(rel, _SDK_NAME) is allowed


def test_own_module_is_told_from_the_shared_one() -> None:
    files = {
        "autobot-backend/security/__init__.py": "import logging\n",
        "autobot-backend/circuit_breaker.py": "from autobot_shared.circuit_breaker import X\n__all__ = ['X']\n",
    }
    python = frozenset(files)
    assert is_own_module("autobot-backend/a.py", "security", python, files.__getitem__)
    assert not is_own_module("autobot-backend/a.py", "circuit_breaker", python, files.__getitem__), "a shim"
    assert not is_own_module("autobot-slm-backend/a.py", "security", python, files.__getitem__), "not its tree"
    assert not is_own_module("autobot_shared/a.py", "redis_client", python, files.__getitem__)


@pytest.mark.parametrize(
    "text",
    [
        'Environment="PYTHONPATH={{ a }}:{{ base | dirname }}/autobot_shared:{{ base }}"',
        'Environment="PYTHONPATH={{ a }}:{{ slm_shared_dir }}"',
        'PYTHONPATH: "{{ code }}:{{ slm_shared_dir }}"',
        "ENV PYTHONPATH=/app:/app/autobot_shared",
        "pythonpath = . autobot-backend autobot_shared",
        "pythonpath =\n    .\n    autobot_shared\n",
        'export PYTHONPATH="${ROOT}/autobot_shared:${PYTHONPATH:-}"',
        "PYTHONPATH=/app/autobot_shared:/app",
        'PYTHONPATH: "{{ slm_shared_dir | default(x) }}"',
    ],
)
def test_a_planted_path_entry_is_found(text: str) -> None:
    assert path_entries(text, frozenset({"slm_shared_dir"}))


@pytest.mark.parametrize(
    "text",
    [
        'Environment="PYTHONPATH={{ a }}:{{ slm_shared_dir | dirname }}"',
        "PYTHONPATH: .  # the script imports autobot_shared from the checkout",
        "# PYTHONPATH=/opt/autobot/autobot_shared was the defect",
        "pythonpath = . autobot-backend\ntestpaths = autobot_shared",
        'chdir: "{{ base }}/autobot_shared"',
        'PYTHONPATH: "{{ slm_shared_dir | default(x) | dirname }}"',
        "PYTHONPATH=/app/autobot_shared_extra:/app",
    ],
)
def test_a_parent_entry_or_unrelated_mention_is_not_found(text: str) -> None:
    assert not path_entries(text, frozenset({"slm_shared_dir"}))


def test_a_directory_variable_is_recognised() -> None:
    assert directory_variables('slm_shared_dir: "{{ slm_base_dir }}/autobot_shared"  # copy') == {"slm_shared_dir"}


@pytest.mark.parametrize(
    "source",
    [
        "sys.path.insert(0, str(root / 'autobot_shared'))",
        "shared = root / 'autobot_shared'\nsys.path.append(str(shared))",
        "for p in (str(a), str(root / 'autobot_shared')):\n    sys.path.insert(0, p)",
        "sys.path.insert(0, os.path.join(root, 'autobot_shared'))",
        "env = {'PYTHONPATH': str(root / 'autobot_shared')}",
        "env = {'PYTHONPATH': '/app/autobot_shared:/app'}",
        "env['PYTHONPATH'] = f'{a}:{root}/autobot_shared:{b}'",
        "env['PYTHONPATH'] = f'{root}/autobot_shared{os.pathsep}{b}'",
        "shared = root / 'autobot_shared'\nenv['PYTHONPATH'] = f'{a}:{shared}'",
    ],
)
def test_a_planted_sys_path_addition_is_found(source: str) -> None:
    assert python_path_entries(parse_cache.parse(source))


@pytest.mark.parametrize(
    "source",
    [
        "sys.path.insert(0, str(root))",
        "sys.path.insert(0, str((root / 'autobot_shared').parent))",
        "path = root / 'autobot_shared' / 'paths.py'",
        "sys.path.insert(0, f'{root}/autobot_shared/{name}')",
        "env = {'PYTHONPATH': '/app/autobot_shared_extra:/app'}",
    ],
)
def test_a_parent_addition_is_not_found(source: str) -> None:
    assert not python_path_entries(parse_cache.parse(source))


#: Runs under pytest.ini's own path entries, in a clean interpreter, so no earlier test's imports answer for it.
_PROBE = """
import importlib, importlib.util
for name in ("retry_mechanism", "circuit_breaker"):
    bare, shared = importlib.import_module(name), importlib.import_module("autobot_shared." + name)
    public = [n for n, v in vars(bare).items() if getattr(v, "__module__", None) == shared.__name__]
    assert public, name + ": the bare route re-exports nothing"
    assert all(getattr(bare, n) is getattr(shared, n) for n in public), name
for name in ("after_commit", "upload_filename_policy", "redis_client"):
    assert importlib.util.find_spec(name) is None, name + " still has a bare route"
"""


def test_each_listed_module_is_one_object_or_has_no_bare_route() -> None:
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(_REPO_ROOT / "pytest.ini", encoding="utf-8")
    entries = [str(_REPO_ROOT / p) for p in ini["pytest"]["pythonpath"].split()]
    done = _hang_guard.run_guarded(
        [sys.executable, "-c", _PROBE],
        cwd=_REPO_ROOT / "docs",
        env={**os.environ, "PYTHONPATH": os.pathsep.join(entries)},
    )
    assert done.returncode == 0, done.stderr[-3000:]
