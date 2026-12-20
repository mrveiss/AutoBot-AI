#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Importing api/files.py must never touch the filesystem (#14217).

A module-level sandbox root constant (`get_data_path(...).resolve()` then `.mkdir(...)`)
ran at module import time, so merely importing this router created
directories wherever the process CWD happened to be — before any request,
before any error boundary existed to catch a bad value. Directory creation
is now an explicit, lazy, idempotent FastAPI router dependency
(``ensure_sandbox_root``) instead.

``utils.paths_manager`` is a process-wide singleton module: whatever ran
first in the pytest session already bound its top-level
``config_manager`` name, so stubbing the ``config`` module per test
(as files_root_path_test.py's loader does) would only ever affect the
*first* load. Each test here instead monkeypatches
``utils.paths_manager.config_manager`` directly — that reassigns
the already-imported module's attribute regardless of import order — and
clears its cache, so sandbox_root() deterministically resolves under this
test's own tmp_path.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import utils.paths_manager as paths_manager_module
from testkit.api_module_loader import load_api_module

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_API_FILES = _BACKEND_ROOT / "api/files.py"


def _point_paths_manager_at(monkeypatch, data_dir: Path) -> None:
    """Make PathsManager.get_data_path(...) resolve under *data_dir*.

    Monkeypatching the class-level 60s cache directly (instead of calling
    clear_cache()) both primes it and restores the prior value afterwards,
    so this test's stubbed config can never leak into an unrelated test
    running within the same cache window.
    """
    fake_manager = MagicMock(**{"get.return_value": {"data": {"directory": str(data_dir)}}})
    monkeypatch.setattr(paths_manager_module, "config_manager", fake_manager)
    monkeypatch.setattr(paths_manager_module.PathsManager, "_paths_cache", None)
    monkeypatch.setattr(paths_manager_module.PathsManager, "_cache_timestamp", None)


def test_import_alone_creates_nothing_on_disk(tmp_path, monkeypatch):
    """Loading the module (equivalent to a fresh import) must be inert."""
    data_dir = tmp_path / "data"
    _point_paths_manager_at(monkeypatch, data_dir)

    load_api_module("_files_lazy_init_import_test", _API_FILES)

    assert not data_dir.exists(), "importing api/files.py must not create the data directory"


def test_ensure_sandbox_root_creates_exactly_the_intended_root(tmp_path, monkeypatch):
    """The explicit init call creates the sandbox root and nothing else."""
    data_dir = tmp_path / "data"
    _point_paths_manager_at(monkeypatch, data_dir)
    mod = load_api_module("_files_lazy_init_ensure_test", _API_FILES)

    mod.ensure_sandbox_root()

    assert mod.sandbox_root().is_dir()
    assert mod.sandbox_root() == (data_dir / "file_manager_root").resolve()
    created = {p for p in tmp_path.rglob("*") if p.is_dir()}
    assert created <= {data_dir, mod.sandbox_root()}, f"unexpected paths created: {created}"


def test_ensure_sandbox_root_is_idempotent(tmp_path, monkeypatch):
    """Calling it repeatedly (once per request) must not error or duplicate work."""
    data_dir = tmp_path / "data"
    _point_paths_manager_at(monkeypatch, data_dir)
    mod = load_api_module("_files_lazy_init_idempotent_test", _API_FILES)

    mod.ensure_sandbox_root()
    mod.ensure_sandbox_root()

    assert mod.sandbox_root().is_dir()


@pytest.mark.parametrize("evil", ["../../etc/passwd", "../etc/shadow"])
def test_relative_traversal_is_rejected_and_creates_nothing_outside_root(tmp_path, monkeypatch, evil):
    """A `..` reference is refused outright — this sandbox forbids any of them."""
    from fastapi import HTTPException

    data_dir = tmp_path / "data"
    _point_paths_manager_at(monkeypatch, data_dir)
    mod = load_api_module("_files_lazy_init_traversal_test", _API_FILES)
    mod.ensure_sandbox_root()

    with pytest.raises(HTTPException) as exc:
        mod.validate_and_resolve_path(evil)
    assert exc.value.status_code == 400

    created = {p for p in tmp_path.rglob("*") if p.is_dir()}
    assert created <= {data_dir, mod.sandbox_root()}, f"escaped the intended root: {created}"


def test_an_absolute_path_is_contained_not_escaped(tmp_path, monkeypatch):
    """`/etc/passwd` addresses the SANDBOX root, not the filesystem root.

    The property that matters is **containment**, not rejection. Asserting
    that this raises would pin a mechanism the resolver deliberately does not
    use: `resolve_within_sandbox` strips the leading `/` (#11823, so `/` can
    address the sandbox root at all), which makes this sandbox-relative
    `etc/passwd` and resolves it *inside* the root.

    That is safe — nothing outside the root is reachable, and the real
    `/etc/passwd` is never touched. An earlier version of this test asserted
    `pytest.raises` here and failed against correct code.
    """
    data_dir = tmp_path / "data"
    _point_paths_manager_at(monkeypatch, data_dir)
    mod = load_api_module("_files_lazy_init_absolute_test", _API_FILES)
    mod.ensure_sandbox_root()

    resolved = mod.validate_and_resolve_path("/etc/passwd")

    assert mod.sandbox_root() in resolved.parents, f"escaped the sandbox: {resolved}"
    assert resolved != Path("/etc/passwd")

    created = {p for p in tmp_path.rglob("*") if p.is_dir()}
    assert created <= {data_dir, mod.sandbox_root()}, f"escaped the intended root: {created}"
