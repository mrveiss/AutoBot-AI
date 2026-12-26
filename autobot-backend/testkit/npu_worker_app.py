# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Import the standalone Windows NPU worker's modules inside the backend suite.

The worker is a flat bundle: its modules import each other by bare name and it ships
its own top-level ``utils`` package, which collides with the backend's. A
:class:`WorkerApp` imports the named modules with the worker's directory in front, keeps
them, and puts the backend's modules back. Code that imports lazily while it runs needs
the worker's modules in place again: run it inside :meth:`WorkerApp.active`.
"""

import importlib
import sys
from contextlib import contextmanager
from types import ModuleType
from typing import Iterator

from autobot_shared.paths import project_root

APP_DIR = project_root() / "autobot-npu-worker" / "resources" / "windows-npu-worker" / "app"
_WORKER_MODULE_NAMES = frozenset(path.stem for path in APP_DIR.glob("*.py"))


def _collides(name: str) -> bool:
    return name in _WORKER_MODULE_NAMES or name == "utils" or name.startswith("utils.")


def _take_out() -> dict[str, ModuleType]:
    return {name: sys.modules.pop(name) for name in tuple(sys.modules) if _collides(name)}


@contextmanager
def _in_place(modules: dict[str, ModuleType]) -> Iterator[None]:
    backend_modules = _take_out()
    sys.modules.update(modules)
    try:
        yield
    finally:
        _take_out()
        sys.modules.update(backend_modules)


class WorkerApp:
    """The named worker modules, imported once and kept apart from the backend's."""

    def __init__(self, *names: str) -> None:
        with _in_place({}):
            sys.path.insert(0, str(APP_DIR))
            try:
                self._named = {name: importlib.import_module(name) for name in names}
                self._modules = {name: module for name, module in sys.modules.items() if _collides(name)}
            finally:
                sys.path.remove(str(APP_DIR))

    def __getitem__(self, name: str) -> ModuleType:
        return self._named[name]

    @contextmanager
    def active(self) -> Iterator[None]:
        """Put the worker's modules in ``sys.modules`` for the duration."""
        with _in_place(self._modules):
            yield
