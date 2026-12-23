# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The table of stand-in modules ``conftest.py`` installs, and the question "is ``M.S`` a mock?" (#23531).

The table is built in a FRESH interpreter that imports only ``conftest`` and runs its ``pytest_configure``
(``python -m testkit.stub_table``),
so it is the state conftest produces and cannot depend on what an earlier-collected test did to
``sys.modules`` (a pop-and-reimport, a private real-load, a restore fixture). ``is_mock_symbol`` answers from
the table alone and imports nothing: a ``make_pkg_stub`` catch-all ``__getattr__`` can import real submodules,
which would change the very state under measurement.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import NonCallableMock

from autobot_shared.env_utils import env_int
from testkit.isolated_child import DATA_DIR_ENV, isolated_child_env, redirect_child_data_roots

_MARK = "STUB_TABLE_JSON="
_TIMEOUT_SECONDS = env_int("AUTOBOT_STUB_TABLE_TIMEOUT", default=600)


_EMPTY_ENTRY: dict[str, Any] = {
    "all_mock": False,
    "mock_attrs": [],
    "own_attrs": [],
    "catch_all": False,
    "real_dir": None,
    "delegated_real": [],
}


def _entry(mod: object) -> dict[str, Any] | None:
    """Describe *mod* when it is a stand-in (whole-module mock, mock attributes, or a pkg-stub catch-all)."""
    if isinstance(mod, NonCallableMock):
        return {**_EMPTY_ENTRY, "all_mock": True}
    if not isinstance(mod, types.ModuleType):
        return None
    attrs = vars(mod)
    mocks = sorted(k for k, v in attrs.items() if isinstance(v, NonCallableMock))
    catch_all = "__stub_real_dir__" in attrs
    if not (mocks or catch_all):
        return None
    delegate = attrs.get("__stub_delegate__")
    return {
        "all_mock": False,
        "delegated_real": [] if delegate is None else sorted(n for n in dir(delegate) if not n.startswith("__")),
        "mock_attrs": mocks,
        "own_attrs": sorted(attrs),
        "catch_all": catch_all,
        "real_dir": attrs.get("__stub_real_dir__"),
    }


def _exec_scope_conftest(index: int, path: str) -> None:
    """Execute a directory ``conftest.py`` by path, as pytest does when it collects a test under that directory."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(f"_scope_conftest_23531_{index}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


def snapshot(scope_conftests: tuple[str, ...] = ()) -> dict[str, dict[str, Any]]:
    """Import ``conftest``, then each *scope_conftests* path in order, and describe every stand-in module left in
    ``sys.modules``: the state a test under those directories starts from (a directory conftest may real-load
    a module the root one stubbed)."""
    redirect_child_data_roots(Path(os.environ[DATA_DIR_ENV]))  # before any application module loads (#22259)
    import conftest

    # pytest runs ``pytest_configure`` after the import and before collection; it real-loads modules the import
    # left as stand-ins (#11532), so the state a test starts from includes it. The data-tree guard it registers
    # needs a live pytest config and writes nothing to ``sys.modules``.
    conftest.register_data_tree_guard = lambda config: None
    conftest.pytest_configure(None)

    for index, path in enumerate(scope_conftests):
        _exec_scope_conftest(index, path)

    table = {}
    for name, mod in list(sys.modules.items()):
        entry = _entry(mod)
        if entry is not None:
            table[name] = entry
    return table


def load_table(backend: Path, scratch: Path, scope_conftests: tuple[Path, ...] = ()) -> dict[str, dict[str, Any]]:
    """Run :func:`snapshot` in a fresh interpreter; any failure is loud.

    The child runs with ``cwd=scratch`` and its data root under *scratch* (``isolated_child_env``), so import-time
    singletons never write into the repo ``data/`` tree; *backend* leads its PYTHONPATH so ``conftest`` imports.
    """
    env = isolated_child_env(scratch, [backend, *sys.path])
    proc = subprocess.run(  # nosec B603  # fixed argv (this interpreter, this module), no user input
        [sys.executable, "-m", "testkit.stub_table", *map(str, scope_conftests)],
        cwd=scratch,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_TIMEOUT_SECONDS,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"stub table subprocess failed ({proc.returncode}):\n{proc.stderr[-4000:]}")
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith(_MARK)]
    if len(lines) != 1:
        raise RuntimeError(f"stub table subprocess printed {len(lines)} result lines:\n{proc.stdout[-2000:]}")
    return json.loads(lines[0][len(_MARK) :])


def is_mock_symbol(table: dict[str, dict[str, Any]], module: str, symbol: str) -> bool:
    """True when ``from module import symbol`` binds a MagicMock under the conftest stub state."""
    entry = table.get(module)
    if entry is None or (symbol.startswith("__") and symbol.endswith("__")):
        return False
    if entry["all_mock"] or symbol in entry["mock_attrs"]:
        return True
    if symbol in entry["own_attrs"] or not entry["catch_all"] or symbol in entry["delegated_real"]:
        return False
    real_dir = entry["real_dir"]
    return real_dir is None or not (Path(real_dir) / f"{symbol}.py").is_file()


if __name__ == "__main__":
    sys.stdout.write(_MARK + json.dumps(snapshot(tuple(sys.argv[1:]))) + "\n")
