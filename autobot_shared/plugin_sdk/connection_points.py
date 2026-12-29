# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Named points the base offers and an installed package fills (#23842).

The base never imports a module. A package states what it provides in the ``provides`` of its own
``plugin.json``: ``{"<point>": {"target": "<dotted module>:<attribute>", "contract": "<MAJOR.MINOR>"}}``. The
manifests are read on the first lookup in whichever process asks (API, worker, script), so nothing has to be
wired at startup and no import order matters. A declaration may name only modules inside its own package, and
counts only when every directory from the source root down to that package is a Python package. Directories
that hold data rather than code are never looked in, and a symlinked directory is never read from. A package
written for a contract version this base does not serve fills nothing, and :meth:`refusals` says why.

Two ways a point can be empty, and a caller that guards something must refuse in both:

- **not declared** -- no installed package offers it;
- **declared but not loadable** -- the package is there and broken; this is logged at error level.

``declared()`` tells them apart for a caller whose safe answer differs. The attribute is looked up on every
call, so a test that patches it on the owning module is honoured.
"""

from __future__ import annotations

import importlib
import json
import os
import stat
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autobot_shared.logging_manager import get_logger

from .base import PluginManifest, base_version_refusal
from .point_catalog import CONTRACTS, PACKAGE_POINTS

logger = get_logger(__name__)

DECLARATION_FILE = "plugin.json"
#: A declaration that was read but cannot be honoured: the point stays declared and yields no provider.
_REFUSED = ""
#: Directory names that hold data, uploads or other written files: nothing under them declares anything.
_DATA_DIRECTORIES = frozenset({"data", "log", "logs", "static", "temp", "tmp", "upload", "uploads", "var", "venv"})


class ConnectionPointUnavailable(RuntimeError):
    """Nothing usable fills a connection point the caller cannot do without."""


@dataclass(frozen=True)
class PointDeclaration:
    """One package's share of a point several packages fill. *why* is set when it is not honoured."""

    package: str
    target: str
    holds: Mapping[str, list[str]]
    why: str | None = None


class ConnectionPoints:
    """The declarations of every package under one source root."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._targets: dict[str, str] | None = None
        self._unreadable = False
        self._refusals: dict[str, str] = {}
        self._shared: dict[str, list[PointDeclaration]] = {}

    def declarations(self, point: str) -> list[tuple[PointDeclaration, Any]]:
        """Each package's declaration of *point* and what its target holds, or None with ``why`` saying why."""
        self._load()
        return [self._loaded(point, declaration) for declaration in self._shared.get(point, [])]

    def _loaded(self, point: str, declaration: PointDeclaration) -> tuple[PointDeclaration, Any]:
        if declaration.why:
            return declaration, None
        module, _, attribute = declaration.target.partition(":")
        try:
            return declaration, getattr(importlib.import_module(module), attribute)
        except Exception:
            logger.error("Connection point %s: %s cannot be loaded", point, declaration.target, exc_info=True)
            why = f"its package {declaration.package} could not be loaded"
            return PointDeclaration(declaration.package, declaration.target, declaration.holds, why), None

    def refusals(self) -> dict[str, str]:
        """``{package: why}`` for every declaration that was read and is not honoured."""
        self._load()
        return dict(self._refusals)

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
            self._refusals = {}
            self._shared = {}
            read = [self._read(path, targets) for path in self._declaration_files(self._root, depth=2)]
            packages = [package for package in read if package]
            self._targets = targets
            logger.info("Connection point declarations read from %s: %s", packages, sorted(targets))
        return self._targets

    def _declaration_files(self, directory: Path, *, depth: int) -> Iterator[Path]:
        """The declaration files of the packages at most *depth* levels below *directory*."""
        for child, linked in self._subdirectories(directory):
            if linked:
                self._refuse_link(child, depth)
                continue
            declaration = child / DECLARATION_FILE
            if not self._is_file(child / "__init__.py"):
                if self._is_file(declaration):
                    logger.warning("Ignoring %s: its directory is not a Python package", declaration)
                continue
            if self._is_file(declaration):
                yield declaration
            if depth > 1:
                yield from self._declaration_files(child, depth=depth - 1)

    def _subdirectories(self, directory: Path) -> list[tuple[Path, bool]]:
        """``(directory, is a symlink)`` for those that may hold code; none when it cannot be listed (logged)."""
        try:
            with os.scandir(directory) as entries:
                return sorted(
                    (directory / entry.name, entry.is_symlink())
                    for entry in entries
                    if entry.name not in _DATA_DIRECTORIES and entry.is_dir()
                )
        except OSError:
            self._cannot_tell("list", directory)
            return []

    def _is_file(self, path: Path) -> bool:
        """Whether *path* is a file. Only "not found" is a no: any other error leaves absence unknown (logged)."""
        try:
            return stat.S_ISREG(os.stat(path).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            self._cannot_tell("check", path)
            return False

    def _cannot_tell(self, action: str, path: Path) -> None:
        logger.warning("Cannot %s %s for connection point declarations", action, path, exc_info=True)
        self._unreadable = True

    def _refuse_link(self, link: Path, depth: int) -> None:
        """A symlinked directory is never read. One that holds a declaration leaves absence unknown (logged)."""
        target = link.resolve()
        if target == self._root or self._read_by_name(target):
            return  # an alias of a directory read under its own name, like the backend's link to itself
        folders = [link]
        if depth > 1:
            folders += [child for child, _linked in self._subdirectories(link)]
        if any([self._is_file(folder / DECLARATION_FILE) for folder in folders]):
            logger.warning("Ignoring the declarations behind the symlinked directory %s", link)
            self._unreadable = True

    def _read_by_name(self, target: Path) -> bool:
        """Whether the walk reaches *target* itself: a package chain under the root, within its depth."""
        if not target.is_relative_to(self._root):
            return False
        parts = target.relative_to(self._root).parts
        chain = [self._root.joinpath(*parts[: level + 1]) for level in range(len(parts))]
        return (
            0 < len(parts) <= 2
            and not _DATA_DIRECTORIES.intersection(parts)
            and all(self._is_file(folder / "__init__.py") for folder in chain)
        )

    def _read(self, path: Path, targets: dict[str, str]) -> str | None:
        """Add what one package provides to *targets*; the package's dotted name, or None when it provides nothing."""
        package = ".".join(path.parent.relative_to(self._root).parts)
        try:
            data = dict(json.loads(path.read_text(encoding="utf-8")))
            provided = data.get("provides", {})
            if not isinstance(provided, dict):  # null too: it says something about points, and nobody can say what
                raise TypeError("provides is not a mapping")
        except (OSError, ValueError, TypeError):
            logger.error("Connection point declaration %s cannot be read", path, exc_info=True)
            self._unreadable = True
            return package
        if not provided:
            return None
        try:
            manifest = PluginManifest.model_validate(data)
        except ValueError:
            logger.error("Manifest %s is not valid; what it provides stays closed", path, exc_info=True)
            self._refusals[package] = "has an invalid plugin.json"
            for point in provided:
                if _is_shared(point):
                    self._share(point, package, _raw_holds(provided[point]), "", "its plugin.json is not valid")
                else:
                    targets[point] = _REFUSED
            return package
        for point, entry in manifest.provides.items():
            refusal = base_version_refusal(manifest.base_version) or _contract_refusal(point, entry.contract)
            taken = point in targets and not _is_shared(point)
            refusal = refusal or _declaration_refusal(point, entry.target, package, taken=taken)
            if refusal:
                logger.error("Connection point %s refused for %s: it %s", point, manifest.name, refusal)
                self._refusals[manifest.name] = refusal
            if _is_shared(point):
                why = f"its package {manifest.name} {refusal}" if refusal else None
                self._share(point, manifest.name, entry.holds, entry.target, why)
            else:
                targets[point] = _REFUSED if refusal else entry.target
        return package

    def _share(self, point: str, package: str, holds: Mapping[str, list[str]], target: str, why: str | None) -> None:
        self._shared.setdefault(point, []).append(PointDeclaration(package, target, holds, why))


def _is_shared(point: str) -> bool:
    contract = CONTRACTS.get(point)
    return contract is not None and contract.many


def _raw_holds(entry: Any) -> dict[str, list[str]]:
    """The names an unvalidated declaration says it holds; empty when that part is unreadable too."""
    holds = entry.get("holds") if isinstance(entry, dict) else None
    if not isinstance(holds, dict):
        return {}
    return {str(name): [str(e) for e in value] for name, value in holds.items() if isinstance(value, list)}


def _contract_refusal(point: str, wanted: str) -> str | None:
    contract = CONTRACTS.get(point)
    if contract is None:
        return f"names '{point}', which is not a connection point"
    if contract.registry != PACKAGE_POINTS and not contract.many:  # nothing would ever read it from a manifest
        return f"names '{point}', which is filled by registering in code, not by a manifest"
    return contract.refusal(wanted)


def _declaration_refusal(point: str, target: str, package: str, *, taken: bool) -> str | None:
    """Why *target* does not fill *point* for *package*; the reason never repeats what the file holds."""
    if taken:
        return "declares a connection point that another package declares too"
    module, separator, attribute = target.partition(":")
    inside = module == package or module.startswith(f"{package}.")
    if separator and attribute and inside:
        return None
    return f"has a target for '{point}' that is not 'module:attribute' inside {package}"
