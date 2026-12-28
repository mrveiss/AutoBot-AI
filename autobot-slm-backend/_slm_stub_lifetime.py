# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Confine ``conftest.py``'s module stubs to this directory (#16069).

`autobot-slm-backend/conftest.py` installs MagicMock stubs for the heavy
imports its tests cannot satisfy — `sqlalchemy`, `models`, `services`,
`user_management` and friends. They were installed at import time and never
withdrawn, so **50 keys survived into every later test in the process**. Because
the stubs carry no spec, a test collected afterwards that imported any of those
names silently received a mock: *a test passing against a MagicMock ORM is
indistinguishable from one passing against the real thing*, and the assertion it
makes is worth nothing either way.

It was not theoretical. Collecting `autobot-slm-backend/` before `repo_tests/`
produced **8 collection errors** in `repo_tests/`; collecting `repo_tests/`
alone produced none.

WHY A REGISTERED PLUGIN, WHICH IS THE ONLY PART THAT IS NOT OBVIOUS. The natural
fix is a `pytest_collectstart` in the conftest that drops the stubs when
collection moves elsewhere. It cannot work: a conftest's own hooks are
directory-scoped. Measured on this tree, such a hook fired **492 times, all for
this directory and zero times for anything else** — it never sees the moment
another tree begins. A plugin registered from `pytest_configure` is global:
**938 calls, 424 of them outside this tree**, including `repo_tests`. That is
the only position from which these keys can be taken back at the right moment.

BOTH PHASES. Test modules are imported during COLLECTION, so the stubs must be
present then; `patch("services.x.y")` and in-function imports resolve during the
RUN, so they must be present then too. Hence two hooks, one rule.

IDENTITY-CHECKED REMOVAL. A key is deleted only while it still holds the very
object this conftest installed. If something later replaced a stub with a real
module, that object is left alone rather than deleted out from under whoever
imported it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

PLUGIN_NAME = "slm-backend-stub-lifetime"


class StubLifetime:
    """Installs and withdraws *stubs* as collection and execution move around.

    Every stub goes in through its OWN ``pytest.MonkeyPatch.setitem`` and comes out through that patch's
    ``undo()``, which puts back whatever ``sys.modules`` held before (or removes the key if there was nothing).
    One patch per key, not one for all of them: ``undo()`` is all-or-nothing, and withdrawal must be
    identity-checked per key. If something replaced a stub with a real module, that key's patch is simply
    forgotten, never undone, so the real module is left alone.
    """

    def __init__(self, root: Path, stubs: Optional[Dict[str, Any]] = None) -> None:
        self._root = root.resolve()
        self._stubs: Dict[str, Any] = {}
        self._patches: Dict[str, pytest.MonkeyPatch] = {}
        for name, stub in (stubs or {}).items():
            self.install(name, stub)

    def install(self, name: str, stub: Any) -> None:
        """Put *stub* in ``sys.modules`` under *name*, remembering what it displaced."""
        self._stubs[name] = stub
        patch = pytest.MonkeyPatch()
        patch.setitem(sys.modules, name, stub)
        self._patches[name] = patch

    def _inside_root(self, location: Any) -> bool:
        if not isinstance(location, str):
            return False
        path = Path(location).resolve()
        return path == self._root or self._root in path.parents

    def _is_ours(self, mod: Any) -> bool:
        """A stub from this suite's ``ModuleStub``, or a module whose file or ``__path__`` is under the root."""
        if type(mod).__name__ == "ModuleStub":
            return True
        locations = [getattr(mod, "__file__", None), *list(getattr(mod, "__path__", None) or [])]
        return any(self._inside_root(loc) for loc in locations)

    def claim(self, name: str) -> bool:
        """Whether the caller should install *name*: True if absent, False if already ours (re-entrancy).

        Raises when a FOREIGN module holds the key. Skipping silently left this suite's own tests importing
        another component's package (#23021), which surfaced as unrelated ``cannot import name`` errors.
        """
        mod = sys.modules.get(name)
        if mod is None:
            return True
        if self._is_ours(mod):
            return False
        where = getattr(mod, "__file__", None) or list(getattr(mod, "__path__", None) or []) or type(mod)
        raise RuntimeError(
            f"autobot-slm-backend/conftest.py needs to install {name!r} but a foreign module already holds it "
            f"({where}). A root plugin or conftest imported a backend package before this conftest ran; "
            f"remove that import rather than letting this suite run against the wrong {name!r}."
        )

    def drop(self) -> None:
        """Withdraw our keys, identity-checked so a real module is never clobbered."""
        for name, stub in self._stubs.items():
            patch = self._patches.pop(name, None)
            if patch is not None and sys.modules.get(name) is stub:
                patch.undo()

    def restore(self) -> None:
        """Reinstate them without displacing anything that arrived meanwhile."""
        for name, stub in self._stubs.items():
            if name not in sys.modules:
                self.install(name, stub)

    def owns(self, node: Any) -> bool:
        """Whether *node* lives in the directory these stubs belong to."""
        raw = getattr(node, "path", None) or getattr(node, "fspath", None)
        if raw is None:
            return False
        path = Path(str(raw)).resolve()
        return path == self._root or self._root in path.parents

    def _apply(self, node: Any) -> None:
        self.restore() if self.owns(node) else self.drop()

    def pytest_collectstart(self, collector: Any) -> None:
        self._apply(collector)

    def pytest_runtest_setup(self, item: Any) -> None:
        self._apply(item)

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item: Any, nextitem: Any):
        """Withdraw before the leak guard's own protocol check (registered earlier, so this wraps it).

        Collection can end inside this directory, leaving the stubs live when the first item of
        another tree starts; ``pytest_runtest_setup`` is too late, the guard has already looked.
        """
        self._apply(item)
        yield


def register_stub_lifetime(
    config: Any, root: Path, stubs: Optional[Dict[str, Any]] = None, lifetime: Optional[StubLifetime] = None
) -> None:
    """Register the lifetime manager once, globally (*lifetime* if the conftest already installed through one)."""
    if not config.pluginmanager.hasplugin(PLUGIN_NAME):
        config.pluginmanager.register(lifetime or StubLifetime(root, stubs), PLUGIN_NAME)
