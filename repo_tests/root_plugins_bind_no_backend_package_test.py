# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A root conftest plugin must bind no backend package (#23021).

pytest.ini puts the backend directory on ``pythonpath``, so a plugin that imports anything resolving through
it (``autobot_shared.logging_manager`` pulls in ``config``, which pulls in ``services``) binds those top-level
names before the SLM backend conftest installs its own ``config``/``services``/``models``/``api``. The SLM
conftest then sees them present, skips its own, and every python-suite shard dies with unrelated-looking
import errors. The failure is import ordering in a fresh interpreter, so this guard runs one: it imports every module
named in the root conftest ``pytest_plugins`` and fails naming the plugin and the module it bound.
"""

from __future__ import annotations

import ast
import configparser
import json
import subprocess  # nosec B404  # fixed argv, no shell, no caller input
import sys

from repo_tests._paths import repo_root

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
    importlib.import_module(plugin)
    bound = sorted(m for m in sys.modules if m.split(".")[0] in roots)
    if bound:
        found[plugin] = bound[0]
print(json.dumps(found))
"""


def _plugin_names() -> list[str]:
    """The string items of the root conftest's module-level ``pytest_plugins`` list."""
    tree = ast.parse(ROOT_CONFTEST.read_text(encoding="utf-8"))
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


def test_no_root_plugin_binds_a_backend_package_at_import():
    proc = subprocess.run(  # nosec B603  # fixed argv, no shell
        [
            sys.executable,
            "-c",
            _PROBE,
            json.dumps(BACKEND_ROOTS),
            json.dumps(_plugin_names()),
            json.dumps(_pytest_pythonpath()),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, f"importing the root plugins failed:\n{(proc.stdout + proc.stderr)[-2000:]}"
    found = json.loads(proc.stdout.strip().splitlines()[-1])
    assert not found, "; ".join(
        f"root plugin {plugin} bound backend module {module} at import; autobot-slm-backend/conftest.py then "
        f"skips installing its own {module.split('.')[0]} (#23021)"
        for plugin, module in found.items()
    )
