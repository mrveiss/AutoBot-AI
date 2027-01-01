# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The table of stand-in modules ``conftest.py`` installs, and the question "is ``M.S`` a mock?" (#23531).

The tables are built in ONE fresh interpreter that imports only ``conftest`` and runs its ``pytest_configure``
(``python -m testkit.stub_table``). Each conftest scope is then an ``os.fork`` of that state (POSIX only), so the
minutes-long base import is paid once however many scopes there are, and no scope sees another's modules.
Each table is the state conftest produces and cannot depend on what an earlier-collected test did to
``sys.modules`` (a pop-and-reimport, a private real-load, a restore fixture). ``is_mock_symbol`` answers from
the table alone and imports nothing: a ``make_pkg_stub`` catch-all ``__getattr__`` can import real submodules,
which would change the very state under measurement.
"""

from __future__ import annotations

import gc
import json
import os
import signal
import subprocess
import sys
import threading
import traceback
import types
from collections import deque
from pathlib import Path
from typing import Any
from unittest.mock import NonCallableMock

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.process_group import ProcessGroupSurvivedError, stop_process_group
from testkit.isolated_child import DATA_DIR_ENV, isolated_child_env, redirect_child_data_roots

_TIMEOUT_SECONDS = env_int_clamped("AUTOBOT_STUB_TABLE_TIMEOUT", 600, min_v=10, max_v=3600)  # registered range
_FORKS = 4  # scope tables built side by side; copy-on-write, so far cheaper than as many interpreters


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


def _import_root_conftest() -> None:
    """Bring this interpreter to the state every test starts from, before any directory conftest."""
    redirect_child_data_roots(Path(os.environ[DATA_DIR_ENV]))  # before any application module loads (#22259)
    import conftest

    # pytest runs ``pytest_configure`` after the import and before collection; it real-loads modules the import
    # left as stand-ins (#11532), so the state a test starts from includes it. The data-tree guard it registers
    # needs a live pytest config and writes nothing to ``sys.modules``.
    conftest.register_data_tree_guard = lambda config: None
    conftest.pytest_configure(None)


def _describe(scope_conftests: list[str]) -> dict[str, dict[str, Any]]:
    """Import each *scope_conftests* path in order, then describe every stand-in module left in ``sys.modules``
    (a directory conftest may real-load a module the root one stubbed)."""
    for index, path in enumerate(scope_conftests):
        _exec_scope_conftest(index, path)

    table = {}
    for name, mod in list(sys.modules.items()):
        entry = _entry(mod)
        if entry is not None:
            table[name] = entry
    return table


def _describe_and_exit(scope_conftests: list[str], out: Path) -> None:
    """The forked child: write its table to *out* and leave without running the parent's exit handlers."""
    status = 1
    try:
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.alarm(_TIMEOUT_SECONDS)  # a hung child would otherwise outlive a killed parent, holding its pipes
        out.write_text(json.dumps(_describe(scope_conftests)), encoding="utf-8")
        status = 0
    except BaseException:  # noqa: B036 - reported through stderr and the exit status
        traceback.print_exc()
    finally:
        try:
            sys.stderr.flush()
        finally:
            os._exit(status)  # a failed flush must not let the child carry on as the parent


def _fork_table(scope_conftests: list[str], out: Path) -> int:
    """Start building one scope's table in a fork, so its conftests leave this interpreter untouched."""
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        _describe_and_exit(scope_conftests, out)
    return pid


def _forked_tables(scopes: list[list[str]], outdir: Path) -> list[dict[str, dict[str, Any]]]:
    """One table per scope, in order, at most ``_FORKS`` at a time.

    A failed fork raises at once. Forks still running share this interpreter's process group, which
    :func:`_run_in_own_group` stops as a whole, so nothing is signalled from here.
    """
    outs = [outdir / f"table_{i}.json" for i in range(len(scopes))]
    running: deque[tuple[int, list[str]]] = deque()

    def reap() -> None:
        pid, scope = running.popleft()
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        if code != 0:
            raise RuntimeError(f"stub table fork failed ({code}) for scope {scope}")

    for scope, out in zip(scopes, outs, strict=True):
        if len(running) == _FORKS:
            reap()
        running.append((_fork_table(scope, out), scope))
    while running:
        reap()
    return [json.loads(out.read_text(encoding="utf-8")) for out in outs]


def _write_tables(request: Path) -> None:
    """Child entry point: ``{"scopes": [[conftest, ...], ...]}`` in, one table per scope beside *request*."""
    scopes = json.loads(request.read_text(encoding="utf-8"))["scopes"]
    _import_root_conftest()
    live = [t.name for t in threading.enumerate() if t is not threading.current_thread()]
    if live:
        sys.stderr.write(f"forking with live threads: {live}\n")
    gc.freeze()  # keeps a child's collections from touching (and so copying) the pages it shares with this one
    tables = _forked_tables(scopes, request.parent)
    request.with_name("tables.json").write_text(json.dumps(tables), encoding="utf-8")


def _run_in_own_group(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str]:
    """Run *argv* as a process-group leader and stop the whole group afterwards: its forks never outlive a
    failure, a timeout or an interrupt. stderr goes to a file, so a surviving fork cannot hold the wait open."""
    log = cwd / "stderr.log"
    with log.open("wb") as sink:
        # No ``with``: its exit waits without limit, for a leader that survived the kill too.
        proc = subprocess.Popen(  # nosec B603  # fixed argv from the caller, no user input
            argv, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=sink, start_new_session=True
        )
        try:
            proc.wait(timeout=_TIMEOUT_SECONDS)
        except BaseException:
            try:
                stop_process_group(proc)
            except ProcessGroupSurvivedError as exc:
                sys.stderr.write(f"{exc}\n")  # the timeout or interrupt on its way must arrive as itself
            raise
        stop_process_group(proc)
    return proc.returncode, log.read_text(encoding="utf-8", errors="replace")


def _child_launch(backend: Path, scratch: Path) -> tuple[list[str], dict[str, str]]:
    """Interpreter and environment for the table child: only the two roots it imports from, and ``-P`` so the
    cwd is not prepended. Never the parent's ``sys.path``: pytest prepends collected test directories to it,
    and ``orchestration/types.py`` found there shadows the stdlib ``types``."""
    return [sys.executable, "-P"], isolated_child_env(scratch, [backend, backend.parent])


def load_tables(
    backend: Path, scratch: Path, scopes: list[tuple[Path, ...]]
) -> dict[tuple[Path, ...], dict[str, dict[str, Any]]]:
    """One stand-in table per scope, from one fresh interpreter; any failure is loud.

    The child runs with ``cwd=scratch`` and its data root under *scratch* (``isolated_child_env``), so import-time
    singletons never write into the repo ``data/`` tree; its import path is :func:`_child_launch`'s.
    """
    request = scratch / "scopes.json"
    request.write_text(json.dumps({"scopes": [[str(c) for c in scope] for scope in scopes]}), encoding="utf-8")
    interpreter, env = _child_launch(backend, scratch)
    code, stderr = _run_in_own_group([*interpreter, "-m", "testkit.stub_table", str(request)], scratch, env)
    if code != 0:
        raise RuntimeError(f"stub table subprocess failed ({code}):\n{stderr[-4000:]}")
    tables = json.loads(request.with_name("tables.json").read_text(encoding="utf-8"))
    return dict(zip(scopes, tables, strict=True))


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
    _write_tables(Path(sys.argv[1]))
