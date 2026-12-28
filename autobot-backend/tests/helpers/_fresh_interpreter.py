# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Run a snippet in a FRESH interpreter with the backend import roots set (#21596).

Lazy-import guards must not inspect ``sys.modules`` in-process: by the time a test
runs, earlier tests have cached modules that Python will never re-import, so a
meta-path finder or a presence check proves nothing about a clean import. A fresh
process has nothing cached, so ``sys.modules`` after the import is the complete
set the import reaches.
"""

from __future__ import annotations

import os
import subprocess
import sys

from autobot_shared.paths import project_root

_BACKEND_DIR = project_root() / "autobot-backend"
_REPO_ROOT = project_root()

_LEAK_SNIPPET = (
    "import sys; "
    "{statement}; "
    "blocked = {blocked!r}; "
    "leaked = sorted(m for m in sys.modules "
    "if any(m == b or m.startswith(b + '.') for b in blocked)); "
    "sys.stdout.write('LEAKED:' + ','.join(leaked) if leaked else 'CLEAN')"
)


def interpreter_loader_env() -> dict[str, str]:
    """The variables that let ``sys.executable`` find ITS OWN shared libpython (#22948).

    A toolchain-provisioned interpreter (``actions/setup-python``) is linked with a RUNPATH to the
    hosted runner's tool cache, which does not exist on a self-hosted host, so ``setup-python``
    exports ``LD_LIBRARY_PATH`` instead. A child started with a scrubbed environment loses it and
    the dynamic loader falls back to the system ``libpython`` of a different patch version: the
    child runs, then segfaults (exit -11). A scrubbed child must keep this one variable.
    """
    value = os.environ.get("LD_LIBRARY_PATH")
    return {"LD_LIBRARY_PATH": value} if value else {}


def run_fresh(script: str, *, timeout: int = 120, inherit_env: bool = True) -> subprocess.CompletedProcess:
    """Run ``script`` via ``python -c`` in a new interpreter (no network, bounded).

    ``inherit_env=False`` runs with ``PYTHONPATH`` (plus the interpreter's loader path) as the only variables.
    """
    env = dict(os.environ) if inherit_env else interpreter_loader_env()
    env["PYTHONPATH"] = f"{_REPO_ROOT}{os.pathsep}{_BACKEND_DIR}"
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_BACKEND_DIR),
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
        check=False,
    )


def assert_import_leaks_nothing(statement: str, blocked: tuple[str, ...]) -> None:
    """Fail if running ``statement`` in a fresh interpreter loads any ``blocked`` name."""
    result = run_fresh(_LEAK_SNIPPET.format(statement=statement, blocked=blocked))
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "CLEAN", f"`{statement}` reached a blocked stack: {result.stdout}\n{result.stderr}"
