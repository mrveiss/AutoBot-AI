# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one loader that executes a Python file by path as a module (#22192).

Test files and standalone scripts live in directories that are not packages, so they are
loaded with ``importlib.util.spec_from_file_location``. Twenty-odd copies of that
body existed, differing only in four choices, which are this function's parameters:

* ``register`` -- put the module in ``sys.modules`` before executing it. Required when the file's
  own ``@dataclass`` or self-references resolve through ``sys.modules[__name__]``.
* ``transient`` -- put the previous ``sys.modules`` entry back afterwards, so the module does not
  leak into the session (the session-finish leak guard, #13361, fails the run otherwise).
* ``source_loader`` -- read a file with no ``.py`` suffix (a git hook script).
* ``package`` -- set ``__package__`` so the file's relative imports resolve.

``transient=True`` registers the module while it executes even when ``register=False``, then restores.
``reimporting`` is for a test that needs a module imported from scratch, under its real name.
``load_module_stubbed`` is the cached variant that executes the file once under a ``sys.modules`` stub set.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import sys
from contextlib import contextmanager
from importlib.abc import Loader
from pathlib import Path
from types import ModuleType
from typing import Any, Iterator, Mapping

_ABSENT: Any = object()


def _make_module(name: str, path: Path, source_loader: bool, package: str | None) -> tuple[ModuleType, Loader]:
    """The unexecuted module for *path* and the loader that will execute it."""
    if source_loader:
        loader = importlib.machinery.SourceFileLoader(name, str(path))
        spec = importlib.util.spec_from_loader(name, loader)
    else:
        spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path} as {name}")
    module = importlib.util.module_from_spec(spec)
    if package is not None:
        module.__package__ = package
    return module, spec.loader


def _restore(name: str, previous: Any) -> None:
    """Put ``sys.modules[name]`` back to *previous*, removing it when there was none."""
    if previous is _ABSENT:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = previous


def load_module_from_path(
    name: str,
    path: str | Path,
    *,
    register: bool = True,
    transient: bool = False,
    source_loader: bool = False,
    package: str | None = None,
) -> ModuleType:
    """Execute *path* as module *name* and return it; see the module docstring for the flags."""
    module, loader = _make_module(name, Path(path), source_loader, package)
    previous = sys.modules.get(name, _ABSENT)
    if register or transient:
        sys.modules[name] = module
    try:
        loader.exec_module(module)
    except BaseException:
        _restore(name, previous)
        raise
    if transient:
        _restore(name, previous)
    return module


_STUBBED: dict[str, ModuleType] = {}


def load_module_stubbed(name: str, path: str | Path, stubs: Mapping[str, Any]) -> ModuleType:
    """Execute *path* once under ``patch.dict(sys.modules, stubs)``; later calls return the same module.

    The module is not registered, and the stubs are gone when the call returns, so the real
    ``sys.modules`` is untouched afterwards.
    """
    from unittest.mock import patch  # test-support only; keeps module import free of unittest.mock

    cached = _STUBBED.get(name)
    if cached is None:
        with patch.dict(sys.modules, dict(stubs)):
            cached = _STUBBED[name] = load_module_from_path(name, path, register=False)
    return cached


@contextmanager
def reimporting(name: str) -> Iterator[None]:
    """Within the block an import of *name* executes it again; afterwards the module loaded before is back.

    A module is reachable in two ways: its ``sys.modules`` entry and the attribute on its parent package. An
    import sets both, so both are put back. With only the first restored, a later patch by dotted path lands on
    the throw-away copy (#13361). A module that was not loaded before stays as the block leaves it.
    """
    loaded = sys.modules.pop(name, None)
    try:
        yield
    finally:
        if loaded is not None:
            sys.modules[name] = loaded
            package, _, attribute = name.rpartition(".")
            if package in sys.modules:
                setattr(sys.modules[package], attribute, loaded)


def reimport_source(name: str) -> str:
    """Import *name* from scratch, which proves that it loads, and return its source."""
    with reimporting(name):
        path = importlib.import_module(name).__file__
    if path is None:
        raise ImportError(f"{name} has no source file")
    return Path(path).read_text(encoding="utf-8")
