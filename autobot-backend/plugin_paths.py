# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the backend looks for plugins, and which of those places it trusts (#18094).

One definition for both plugin hosts: the startup ``PluginManager`` (``initialization/lifespan.py``)
and the API's ``PluginLoader`` (``plugin_manager.py``). They used to restate the search list each,
and only the API one handed credential resolvers over, so the plugin instance the backend actually
runs never received its resolver.

Search order is unchanged: deployed core, deployed community, then the development fallback
relative to the working directory. Trust is narrower than search: a credential resolver reaches
only a plugin under the deployed core root or this checkout's own ``plugins/core-plugins``. The
working-directory fallback is never trusted by its relative spelling, so starting the backend from
another directory cannot make that directory's ``plugins/core-plugins`` count as built-in.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Mapping

from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import ProjectRootUndeterminable, is_checkout_root, project_root
from autobot_shared.ssot_config import config

logger = get_logger(__name__)

_CORE = "core-plugins"
_COMMUNITY = "community-plugins"
#: The shipped-core list, a sibling of ``core-plugins/``. The ansible plugins sync writes it (#21962) from the
#: repo's own ``plugins/core-plugins`` -- the one place the list is produced; it is never hand-maintained.
CORE_MANIFEST_NAME = "core-plugins.manifest.json"


def plugin_search_dirs() -> list[Path]:
    """Directories a plugin host searches, first match wins on a name conflict."""
    root = config.path.plugins_path
    dev = Path("plugins")
    return [root / _CORE, root / _COMMUNITY, dev / _CORE, dev / _COMMUNITY]


def checkout_core_root() -> Path | None:
    """This source checkout's own ``plugins/core-plugins``, or None when the code runs from an install (#18101).

    Anchored to the canonical project root, not to this file's depth: in a checkout that is the repo
    root, so the directory exists. On a deployed install the root is the install directory, which has no
    ``.git``, and the synced plugins live under ``config.path.plugins_path`` instead -- there is no
    checkout root there, and naming one would put a phantom among the trusted roots.
    """
    try:
        root = project_root()
    except ProjectRootUndeterminable:
        return None
    return root / "plugins" / _CORE if is_checkout_root(root) else None


def trusted_plugin_roots() -> list[Path]:
    """Built-in roots: a credential resolver is injected only into a plugin under one of these."""
    roots = [config.path.plugins_path / _CORE]
    checkout = checkout_core_root()
    return roots if checkout is None else [*roots, checkout]


def _manifest_names(root: Path) -> frozenset[str]:
    """The names the sync shipped beside *root*; missing or unreadable means none (fail closed)."""
    manifest = root.parent / CORE_MANIFEST_NAME
    try:
        names = json.loads(manifest.read_text(encoding="utf-8"))
        if isinstance(names, list) and all(isinstance(n, str) for n in names):
            return frozenset(names)
    except (OSError, ValueError):
        pass
    logger.warning("Core plugins manifest %s is missing or unreadable: no plugin under %s is bundled", manifest, root)
    return frozenset()


def shipped_core_names(root: Path) -> frozenset[str]:
    """Plugin directory names that ship as core under *root* (#21962).

    This checkout's own ``plugins/core-plugins`` is the source the manifest is generated from, so its
    directories are the list. Any other core root takes only what its shipped manifest names. An
    unreadable checkout directory fails closed with an empty set.
    """
    checkout = checkout_core_root()
    if checkout is None or root.resolve() != checkout.resolve():
        return _manifest_names(root)
    try:
        return frozenset(p.name for p in root.iterdir() if p.is_dir() and p.name != "__pycache__")
    except OSError as exc:
        logger.warning("Core plugins directory %s is unreadable (%s): no plugin under it is bundled", root, exc)
        return frozenset()


def shipped_names_by_root(roots: Iterable[Path]) -> dict[Path, frozenset[str]]:
    """Read each core root's shipped list once, keyed by the resolved root (blocking I/O: call off the loop).

    One read and at most one warning per root per call; the caller holds the result for one admit (#21962).
    """
    resolved = {root.resolve(): root for root in roots}
    return {key: shipped_core_names(root) for key, root in resolved.items()}


def is_shipped_core(location: Path, shipped: Mapping[Path, frozenset[str]]) -> bool:
    """True when *location* (symlinks followed) is a directory *shipped* names under its core root.

    A directory under a core root that the list does not name is a stray, not bundled (#21962).
    """
    resolved = location.resolve()
    for root, names in shipped.items():
        try:
            top = resolved.relative_to(root).parts[:1]
        except ValueError:
            continue
        if top and top[0] in names:
            return True
    return False
