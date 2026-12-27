# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Named points the base offers and an installed package fills (#23842).

The base never imports a module. A package states what it provides in its own directory, in
``connection_points.json``: ``{"<point>": "<dotted module>:<attribute>"}``. The files are read on the first
lookup in whichever process asks (API, worker, script), so nothing has to be wired at startup and no import
order matters. A declaration may name only modules inside its own package.

Two ways a point can be empty, and a caller that guards something must refuse in both:

- **not declared** -- no installed package offers it;
- **declared but not loadable** -- the package is there and broken; this is logged at error level.

``declared()`` tells them apart for a caller whose safe answer differs. The attribute is looked up on every
call, so a test that patches it on the owning module is honoured.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

DECLARATION_FILE = "connection_points.json"
#: A declaration that was read but cannot be honoured: the point stays declared and yields no provider.
_REFUSED = ""


class ConnectionPointUnavailable(RuntimeError):
    """Nothing usable fills a connection point the caller cannot do without."""


class ConnectionPoints:
    """The declarations of every package under one source root."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._targets: dict[str, str] | None = None
        self._unreadable = False

    def declared(self, point: str) -> bool:
        """Whether a package offers *point*; also True when a declaration is unreadable, so absence is unknown."""
        return point in self._load() or self._unreadable

    def provider(self, point: str) -> Any | None:
        """What fills *point*, or None when nothing does or it cannot be loaded (logged)."""
        target = self._load().get(point)
        if not target:
            if target == _REFUSED or self._unreadable:
                logger.error("Connection point %s has no usable declaration; it stays closed", point)
            return None
        module, _, attribute = target.partition(":")
        try:
            return getattr(importlib.import_module(module), attribute)
        except Exception:
            logger.error(
                "Connection point %s is declared by an installed package but %s cannot be loaded; it stays closed",
                point,
                target,
                exc_info=True,
            )
            return None

    def require(self, point: str) -> Any:
        """What fills *point*; raises ``ConnectionPointUnavailable`` when there is nothing to call."""
        found = self.provider(point)
        if found is None:
            raise ConnectionPointUnavailable(f"Connection point {point} is not available")
        return found

    def _load(self) -> dict[str, str]:
        if self._targets is None:
            targets: dict[str, str] = {}
            for pattern in (f"*/{DECLARATION_FILE}", f"*/*/{DECLARATION_FILE}"):
                for path in sorted(self._root.glob(pattern)):
                    self._read(path, targets)
            self._targets = targets
        return self._targets

    def _read(self, path: Path, targets: dict[str, str]) -> None:
        """Add one package's declarations to *targets*; a directory that is not a package is not one."""
        real = path.parent.resolve()
        if real != path.parent and real.is_relative_to(self._root):
            return  # a symlink to a directory under this root: the package is read under its own name
        if not (path.parent / "__init__.py").is_file():
            logger.warning("Ignoring %s: its directory is not a Python package", path)
            return
        package = ".".join(path.parent.relative_to(self._root).parts)
        try:
            entries = dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            logger.error("Connection point declaration %s cannot be read", path, exc_info=True)
            self._unreadable = True
            return
        for point, target in entries.items():
            targets[point] = _accepted(point, target, package, taken=point in targets)


def _accepted(point: str, target: Any, package: str, *, taken: bool) -> str:
    """*target* when it is a usable declaration of *package*, else ``_REFUSED`` (logged)."""
    module, separator, attribute = str(target).partition(":")
    inside = module == package or module.startswith(f"{package}.")
    if taken or not (separator and attribute and inside):
        reason = "a second package declares it" if taken else f"{target!r} is not a member of {package}"
        logger.error("Connection point %s refused: %s", point, reason)
        return _REFUSED
    return str(target)
