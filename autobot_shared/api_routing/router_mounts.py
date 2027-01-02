# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Mount prefixes of routes served through a chain of ``include_router`` calls (#21428, #12745).

A router the registry mounts includes others, and they include more: ``api/user_management/router.py`` mounts
``teams.py``; ``api.codebase_analytics`` is a **package** whose ``router`` is re-exported twice before
``router.py`` builds it and mounts every module under ``endpoints/`` with ``router.include_router(charts.router)``.
This follows the chain by reading source, composing the prefix at every level::

    registry prefix + router's own ``APIRouter(prefix=)`` + ``include_router(prefix=)`` + child's own prefix

The child's own prefix is NOT in the returned value (callers add it from the child's file), the same
contract as ``router_prefixes.module_included_router_files``.

Two readers use it: the endpoint inventory (``api_endpoint_scanner``) through :func:`served_mounts`, and the
unconnected-code gate (``repo_tests/_unconnected_routes``) through :func:`package_mounts`.

WHY THIS IS NOT INSIDE ``router_prefixes``
------------------------------------------
``router_prefixes.resolve_registry_targets`` is also read by the blocking ``api-wiring`` audit and by repo_tests
oracles that pin its exact output. Changing what it returns re-measures all of them (#21467), so the wider walk
sits beside it and reuses its grammar (``file_router_prefix``, ``include_router_prefixes``,
``INCLUDE_ROUTER_NAME_RE``).

``autobot_shared/api_routing/mount_graph.py`` walks ``include_router`` with ``ast`` too, but it does not serve
here: its import table binds only imported names that contain "router", so ``from .endpoints import charts``
followed by ``charts.router`` is never bound to the module ``charts`` that this walk needs.

WHAT THIS CANNOT SEE
--------------------
* A router that is not bound by a ``from <module> import <name>`` (``import pkg.mod as m``, a router built
  in a function, one looked up by ``getattr`` or ``importlib``).
* A hub or ``__init__`` whose router variable is not named ``router``, or is not built by ``router =
  APIRouter(`` at the start of a line: it yields no mounts, so its routes fall back to the loose forms.
* A file that does not parse: none of its imports are read, so nothing it includes is followed.
* ``include_router(router=x.router)`` (the keyword form): the router it names is not seen.
* The text of ``include_router(`` is read wherever it appears: an include inside ``if``/``try``/a function
  counts as unconditional, and one in a comment or docstring counts.
* ``from .sub import router`` binds ``sub/router.py`` before ``sub/__init__.py`` when both exist.
* An include whose prefix is a variable or an f-string: ``include_router_prefixes`` reads only literals.
* A router included at the same name twice with and without a prefix: the prefixed form wins.
* A module that declares several routers, with different prefixes: the first ``APIRouter(prefix=)`` is used.
"""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterable
from pathlib import Path

from autobot_shared.api_routing import router_prefixes as routing

_ROUTER_DEF_RE = re.compile(r"^router\s*(?::[^=\n]+)?=\s*APIRouter\(", re.MULTILINE)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def _imports(source: str) -> list[ast.ImportFrom]:
    """Every ``from ... import`` of *source*, the top-level ones last so that their bindings win."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    found = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    return sorted(found, key=lambda node: (-node.col_offset, node.lineno))


def _anchor(backend_dir: Path, file: Path, level: int, module: str) -> Path:
    """The path an import's module part names: relative to *file*'s package, or from the backend root."""
    parts = module.split(".") if module else []
    if not level:
        return backend_dir.joinpath(*parts)
    return file.parent.joinpath(*([".."] * (level - 1)), *parts)


def _source_file(anchor: Path, name: str) -> tuple[Path, bool] | None:
    """The file *name* is served from when imported out of *anchor*, and whether its ``router`` is meant.

    A submodule (used as ``name.router``) and the name ``router`` stand for the file's router, which may be a
    re-export to follow. Any other name is a router the module itself binds, so the module is the file.
    """
    for candidate, is_submodule in (
        (anchor / f"{name}.py", True),
        (anchor / name / "__init__.py", True),
        (anchor.with_suffix(".py"), False),
        (anchor / "__init__.py", False),
    ):
        if candidate.is_file():
            return Path(os.path.normpath(candidate)), is_submodule or name == "router"
    return None


def _bindings(backend_dir: Path, file: Path, source: str) -> dict[str, tuple[Path, bool]]:
    """``{bound name: (file, follow)}`` for every ``from <module> import <name>`` that names a file of this tree."""
    bound: dict[str, tuple[Path, bool]] = {}
    for node in _imports(source):
        anchor = _anchor(backend_dir, file, node.level, node.module or "")
        for alias in node.names:
            found = _source_file(anchor, alias.name) if alias.name != "*" else None
            if found is not None:
                bound[alias.asname or alias.name] = found
    return bound


def _router_home(backend_dir: Path, file: Path, seen: frozenset[Path] = frozenset()) -> Path | None:
    """The file that builds the ``router`` *file* exports, following ``from .x import router`` re-exports."""
    source = _read(file)
    if _ROUTER_DEF_RE.search(source):
        return file
    target, _ = _bindings(backend_dir, file, source).get("router", (None, False))
    if target is None or target in seen or target == file:
        return None
    return _router_home(backend_dir, target, seen | {file})


def _add(found: dict[Path, list[str]], file: Path, prefix: str) -> None:
    known = found.setdefault(file, [])
    if prefix not in known:
        known.append(prefix)


def _walk(backend_dir: Path, file: Path, mount: str, found: dict[Path, list[str]], seen: frozenset[Path]) -> None:
    """Record every module *file* includes (and theirs) with its mount prefix, composing prefixes per level."""
    source = _read(file)
    served = f"{mount}{routing.file_router_prefix(source)}"
    bound = _bindings(backend_dir, file, source)
    prefixes: dict[str, list[str]] = {}
    for target, prefix in routing.include_router_prefixes(source):
        prefixes.setdefault(target.split(".")[0], []).append(prefix)
    for name in dict.fromkeys(routing.INCLUDE_ROUTER_NAME_RE.findall(source)):
        child, follow = bound.get(name, (None, False))
        if child is not None and follow:
            child = _router_home(backend_dir, child) or child
        if child is None or child in seen:  # checked after the re-export is followed: it can lead back
            continue
        for inc_prefix in prefixes.get(name, [""]):
            _add(found, child, f"{served}{inc_prefix}")
            _walk(backend_dir, child, f"{served}{inc_prefix}", found, seen | {child})


def package_mounts(backend_dir: Path, entries: Iterable[tuple[str, str]]) -> dict[Path, list[str]]:
    """``{file: every mount prefix}`` for the registry entries that name a *package*, through its router chain.

    Module entries are not touched here: ``router_prefixes.resolve_registry_target_prefixes`` owns them.
    """
    found: dict[Path, list[str]] = {}
    for module_path, prefix in entries:
        target = backend_dir.joinpath(*module_path.split("."))
        if target.with_suffix(".py").is_file() or not (target / "__init__.py").is_file():
            continue
        home = _router_home(backend_dir, target / "__init__.py")
        if home is not None:
            _add(found, home, prefix)
            _walk(backend_dir, home, prefix, found, frozenset({home}))
    return found


def served_mounts(backend_dir: Path, entries: Iterable[tuple[str, str]]) -> dict[Path, list[str]]:
    """``{file: every mount prefix}`` for every router the registry *entries* serve, however deeply included.

    The registry's own mount of a file comes first, then the ones reached through an include. The result
    follows the entries and each file's ``include_router`` calls, never the order files are listed on disk.
    """
    entries = list(entries)
    found = {path: list(ps) for path, ps in routing.resolve_registry_target_prefixes(backend_dir, entries).items()}
    walked = package_mounts(backend_dir, entries)
    for module_path, prefix in entries:
        module_file = backend_dir.joinpath(*module_path.split(".")).with_suffix(".py")
        if module_file.is_file():  # ``module.router`` includes, which the shared resolver does not follow
            _walk(backend_dir, module_file, prefix, walked, frozenset({module_file}))
    for path, prefixes in walked.items():
        for prefix in prefixes:
            _add(found, path, prefix)
    return found
