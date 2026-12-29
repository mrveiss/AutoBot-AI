# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which packages can load, in what order, and why the others are held back (#18502, #23843).

A package requires its ``dependencies`` and the parent it ``extends``. :func:`plan_load_order` answers from the
manifests alone; :func:`hold_reason` and :func:`switch_off_orphans` answer from what is running in this process.
"""

from __future__ import annotations

import logging
from graphlib import TopologicalSorter
from typing import Collection, Dict, Iterable, List, Mapping, Tuple

from .base import BASE_PACKAGE, BasePlugin, PluginManifest, PluginStatus, base_version_refusal

logger = logging.getLogger(__name__)

#: Names whose ``disable()`` is under way in this process.
_switching_off: set[str] = set()

Graph = Mapping[str, Collection[str]]


def requirements(manifest: PluginManifest) -> List[str]:
    """The packages *manifest* needs: its dependencies and, unless that is the base, its parent."""
    parent = set() if manifest.extends == BASE_PACKAGE else {manifest.extends}
    return sorted(set(manifest.dependencies) | parent)


def ordered_names(graph: Graph) -> List[str]:
    """The names, each after what it requires, ties by name. *graph* is acyclic; absent names are ignored."""
    sorter = TopologicalSorter({name: set(needs) & set(graph) for name, needs in graph.items()})
    sorter.prepare()
    order: List[str] = []
    while ready := sorted(sorter.get_ready()):  # each round is done before the next, so none ready means finished
        order.extend(ready)
        sorter.done(*ready)
    return order


def _cycle_from(graph: Graph, start: str) -> List[str] | None:
    """The shortest way from *start* back to itself, or None. Asked of every name, so every cycle is found."""
    paths, seen = [[start]], set()
    while paths:
        path = paths.pop(0)
        for need in sorted(graph.get(path[-1], ())):
            if need == start:
                return [*path, start]
            if need in graph and need not in seen:
                seen.add(need)
                paths.append([*path, need])
    return None


def plugin_form_refusal(manifest: PluginManifest) -> str | None:
    """Why *manifest* cannot be a plugin of a plugin directory or an install: what it declares, or has no code."""
    if manifest.provides:
        return "declares connection points (provides), which only a package inside the backend can fill"
    if not manifest.entry_point:
        return "has no entry_point, so the plugin loader has nothing to load"
    return None


def _own_refusal(manifest: PluginManifest, graph: Graph, invalid: Mapping[str, str]) -> str | None:
    """Why this package is refused for itself: its contract version, a cycle, or a name nothing provides."""
    if reason := base_version_refusal(manifest.base_version):
        return reason
    if reason := plugin_form_refusal(manifest):
        return reason
    if cycle := _cycle_from(graph, manifest.name):
        return f"is in a dependency cycle: {' -> '.join(cycle)}"
    missing = [need for need in graph[manifest.name] if need not in graph and need not in invalid]
    if missing:
        names = ", ".join(f"'{need}'" for need in missing)
        return f"needs {names}, not found"
    return None


def _refuse_dependents(graph: Graph, refused: Dict[str, str], invalid: Mapping[str, str]) -> None:
    """Refuse, with its own reason, everything that needs a refused package, however far down."""
    changed = True
    while changed:
        changed = False
        for name in sorted(set(graph) - set(refused)):
            for need in graph[name]:
                why = refused.get(need) or (invalid.get(need) if need not in graph else None)
                if why:
                    refused[name] = f"needs '{need}', which is refused: {why}"
                    changed = True
                    break


def plan_load_order(
    manifests: Iterable[PluginManifest], invalid: Mapping[str, str] | None = None
) -> Tuple[List[PluginManifest], Dict[str, str]]:
    """``(manifests in load order, {name: why it is refused})``; *invalid* names manifests that did not validate."""
    invalid = invalid or {}
    by_name = {manifest.name: manifest for manifest in manifests}
    graph = {name: requirements(manifest) for name, manifest in by_name.items()}
    refused = {name: why for name, m in by_name.items() if (why := _own_refusal(m, graph, invalid))}
    _refuse_dependents(graph, refused, invalid)
    accepted = {name: needs for name, needs in graph.items() if name not in refused}
    return [by_name[name] for name in ordered_names(accepted)], refused


def parents_first(manifests: Iterable[PluginManifest]) -> List[str]:
    """Names in load order for packages already running; any caught in a cycle come last."""
    graph = {manifest.name: requirements(manifest) for manifest in manifests}
    looped = {name for name in graph if _cycle_from(graph, name)}
    return ordered_names({name: needs for name, needs in graph.items() if name not in looped}) + sorted(looped)


def follow_order(plugins: Mapping[str, BasePlugin]) -> List[str]:
    """The loaded names, parents before children. With no child loaded there is nothing to order."""
    if all(plugin.manifest.extends == BASE_PACKAGE for plugin in plugins.values()):
        return list(plugins)
    return parents_first(plugin.manifest for plugin in plugins.values())


def parent_active(manifest: PluginManifest, plugins: Mapping[str, BasePlugin]) -> bool:
    """Whether the parent is running and enabled. Anything else, unknown included, is no."""
    if manifest.extends == BASE_PACKAGE:
        return True
    parent = plugins.get(manifest.extends)
    return parent is not None and parent.status == PluginStatus.ENABLED


def hold_reason(
    manifest: PluginManifest, plugins: Mapping[str, BasePlugin], off: Collection[str], absent: str = "did not load"
) -> Tuple[str, bool] | None:
    """Why *manifest* may not run yet, as ``(reason, by an operator's choice)``; None when it may.

    *off* names the packages an operator has not enabled. A dependency only has to be loaded; a parent has to be
    loaded and enabled. "Disabled" is said only of a package in *off* or one that was switched off; a parent that
    is registered but never reached enabled did not start, which is nobody's choice.
    """
    for need in requirements(manifest):
        is_parent = need == manifest.extends
        plugin = plugins.get(need)
        if plugin is not None and (not is_parent or plugin.status == PluginStatus.ENABLED):
            continue
        disabled = need in off or (plugin is not None and plugin.status == PluginStatus.DISABLED)
        word = "parent" if is_parent else "dependency"
        state = "is disabled" if disabled else "did not start" if plugin is not None else absent
        return f"{word} '{need}' {state}", disabled
    return None


def switching_off(name: str) -> bool:
    """Whether *name*'s ``disable()`` is under way in this process; it is not to be enabled meanwhile."""
    return name in _switching_off


async def switch_off(plugin: BasePlugin) -> bool:
    """Disable *plugin*, and say whether its own ``disable()`` succeeded; nothing is raised.

    The status is DISABLED before ``disable()`` is awaited, so its children can follow at once. A call made while
    one is under way for the same name returns True at once, having nothing of its own to report: a ``disable()``
    that dispatches a hook reaches here again through the status sync, and must not run twice.
    """
    name = plugin.manifest.name
    plugin.status = PluginStatus.DISABLED
    if name in _switching_off:
        return True
    _switching_off.add(name)
    try:
        await plugin.disable()
        return True
    except Exception:  # noqa: BLE001 -- the others must still be switched off
        logger.error("Plugin %s failed to disable; it is marked off", name, exc_info=True)
        return False
    finally:
        plugin.status = PluginStatus.DISABLED
        _switching_off.discard(name)


async def switch_off_orphans(plugins: Mapping[str, BasePlugin]) -> None:
    """Disable every enabled package whose parent is not running and enabled, parents before children.

    No stored decision is touched: the package comes back when its parent does.
    """
    for name in follow_order(plugins):
        plugin = plugins[name]
        if plugin.status != PluginStatus.ENABLED or parent_active(plugin.manifest, plugins):
            continue
        logger.info("Plugin %s: parent '%s' is not active; switching it off", name, plugin.manifest.extends)
        await switch_off(plugin)
