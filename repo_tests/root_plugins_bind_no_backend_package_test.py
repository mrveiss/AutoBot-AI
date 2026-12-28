# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A root conftest plugin must bind no backend package (#23021).

pytest.ini puts the backend directory on ``pythonpath``, so a plugin that imports anything resolving
through it (``autobot_shared.logging_manager`` pulls in ``config``, which pulls in ``services``) binds
those top-level names before the SLM backend conftest installs its own ``config``/``services``/
``models``/``api``. The SLM conftest then sees them present, skips its own, and every python-suite
shard dies with unrelated-looking import errors. The failure is import ordering in a fresh
interpreter, so this guard runs one: it imports every module named in the root conftest
``pytest_plugins`` and fails naming each plugin and the modules that plugin newly bound.
"""

from __future__ import annotations

import ast
import configparser
import json
import subprocess  # nosec B404  # fixed argv, no shell, no caller input
import sys

from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache

REPO_ROOT = repo_root()
ROOT_CONFTEST = REPO_ROOT / "conftest.py"
PYTEST_INI = REPO_ROOT / "pytest.ini"
#: Top-level names the SLM backend conftest installs for itself; the backend owns real packages of each.
BACKEND_ROOTS = ("config", "services", "models", "api")
# Floor: a parse that found no plugins would pass vacuously.
MIN_PLUGINS = 5

_PROBE = """
import importlib, json, sys
roots, plugins = json.loads(sys.argv[1]), json.loads(sys.argv[2])
sys.path[:0] = json.loads(sys.argv[3])
found = {}
for plugin in plugins:
    before = {m for m in sys.modules if m.split(".")[0] in roots}
    importlib.import_module(plugin)
    after = {m for m in sys.modules if m.split(".")[0] in roots}
    if after - before:
        found[plugin] = sorted(after - before)
print(json.dumps(found))
"""


def _plugin_names() -> list[str]:
    """The string items of the root conftest's module-level ``pytest_plugins`` list."""
    tree = parse_cache.parse(ROOT_CONFTEST.read_text(encoding="utf-8"), str(ROOT_CONFTEST))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "pytest_plugins" for t in node.targets):
            return _literal_names(node.value.elts)
    raise AssertionError("FIX THE SWEEP: root conftest no longer assigns pytest_plugins")


def _literal_names(elts: list[ast.expr]) -> list[str]:
    """Every entry must be a string literal: a computed one would be silently unprobed."""
    bad = [ast.dump(e) for e in elts if not (isinstance(e, ast.Constant) and isinstance(e.value, str))]
    assert not bad, f"FIX THE SWEEP: non-literal pytest_plugins entries cannot be probed: {bad}"
    return [e.value for e in elts]


def _pytest_pythonpath() -> list[str]:
    """pytest.ini ``pythonpath`` entries as absolute paths, the order pytest puts them on ``sys.path``."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read(PYTEST_INI, encoding="utf-8")
    return [str(REPO_ROOT / entry) for entry in parser["pytest"]["pythonpath"].split()]


def test_the_plugin_list_and_pythonpath_are_found():
    assert len(_plugin_names()) >= MIN_PLUGINS, "FIX THE SWEEP: fewer root plugins parsed than expected"
    assert str(REPO_ROOT / "autobot-backend") in _pytest_pythonpath(), "FIX THE SWEEP: backend left pythonpath"


def _run_probe(plugins: list[str], cwd, path_prefix: list[str]) -> dict[str, list[str]]:
    """Import ``plugins`` in a fresh interpreter; map each to the backend modules it alone newly bound."""
    proc = subprocess.run(  # nosec B603  # fixed argv, no shell
        [sys.executable, "-c", _PROBE, json.dumps(BACKEND_ROOTS), json.dumps(plugins), json.dumps(path_prefix)],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, f"importing the root plugins failed:\n{(proc.stdout + proc.stderr)[-2000:]}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_no_root_plugin_binds_a_backend_package_at_import():
    found = _run_probe(_plugin_names(), REPO_ROOT, _pytest_pythonpath())
    assert not found, "; ".join(
        f"root plugin {plugin} bound backend module {modules[0]} at import; autobot-slm-backend/conftest.py then "
        f"skips installing its own {modules[0].split('.')[0]} (#23021)"
        for plugin, modules in found.items()
    )


def _write_fake_plugins(root) -> None:
    """A ``config`` package plus one plugin that binds it and one that does not."""
    (root / "config").mkdir()
    (root / "config" / "__init__.py").write_text("", encoding="utf-8")
    (root / "fake_binding_plugin.py").write_text("import config\n", encoding="utf-8")
    (root / "fake_innocent_plugin.py").write_text("import json\n", encoding="utf-8")


def test_probe_blames_only_the_plugin_that_bound_the_module(tmp_path):
    _write_fake_plugins(tmp_path)
    found = _run_probe(["fake_binding_plugin", "fake_innocent_plugin"], tmp_path, [str(tmp_path)])
    assert found == {"fake_binding_plugin": ["config"]}


def test_probe_reports_nothing_for_an_innocent_plugin(tmp_path):
    _write_fake_plugins(tmp_path)
    assert _run_probe(["fake_innocent_plugin"], tmp_path, [str(tmp_path)]) == {}
