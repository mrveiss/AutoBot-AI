# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The runtime half of the double-load guard over the full hermeticity population (#22946).

Sweep-only: the import-hermeticity-sweep workflow names this file on its pytest command line, and pytest collects
a file named there whatever its name. The name matches no ``python_files`` pattern, so the python-suite shards
never collect it, and the full one-interpreter-per-module run never appears there as a skip (owner 2026-12-13).
The controls proving the hook can fail live in ``import_double_load_test.py``, which every shard runs.
"""

from __future__ import annotations

import os
import tempfile

from repo_tests.import_double_load_test import _REPO_ROOT, _require_reached, _sandbox_with_hook
from repo_tests.import_hermeticity_test import _MODULES_ENV
from repo_tests.import_hermeticity_test import REACH as _SWEEP_REACH
from repo_tests.import_hermeticity_test import _probe, _selection


def test_no_module_executes_twice_when_imported_in_the_sandbox() -> None:
    """Runtime half over the hermeticity sweep's population (or a pull request's subset of it)."""
    population = _SWEEP_REACH.examined(_REPO_ROOT)
    examined = _selection(_REPO_ROOT, population, os.environ.get(_MODULES_ENV, ""))
    _require_reached(population, examined)
    failures, probed = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        sandbox = _sandbox_with_hook(tmp, [str(_REPO_ROOT)])
        for entry in examined:
            ok, detail = _probe(entry.path_entry(_REPO_ROOT), entry.module, sandbox_dir=sandbox)
            probed += 1
            if not ok and ("double load" in detail or detail.startswith("TIMEOUT")):  # a hang is not a clean probe
                failures.append(f"{entry.tree}  {entry.module}  {detail}")
    assert probed == len(examined), f"probed {probed} of {len(examined)} selected modules"
    assert not failures, "module(s) executed twice in one process:\n" + "\n".join(failures)
