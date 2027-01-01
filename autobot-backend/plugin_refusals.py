# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Why a package is refused or held back, as the plugin routes answer it (#23843).

Two kinds of reason. What the files on disk decide (an invalid manifest, an unsupported base version, a cycle,
a name nothing provides) and what an operator or this process decides (a parent that is disabled or not loaded).
"""

from typing import Any, Callable, Collection, Dict, List, Mapping, NoReturn, Tuple

from fastapi import HTTPException, status
from pydantic import BaseModel

from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_sdk import PluginLoader, PluginRegistry
from autobot_shared.plugin_sdk.base import BASE_PACKAGE, BasePlugin, PluginManifest, PluginStatus
from autobot_shared.plugin_sdk.lifecycle import enable_attributed
from autobot_shared.plugin_sdk.package_claims import claim_holder, claim_refusals, claimants
from autobot_shared.plugin_sdk.package_order import hold_reason, parent_active, plan_load_order, requirements
from module_connections import connections

logger = get_logger(__name__)

_CLAIM_UNCHECKED = "the claim cannot be checked right now, try again"
#: Added to an answer when the plugin is off but its own ``disable()`` or ``shutdown()`` raised.
SHUTDOWN_FAILED = "; its own shutdown step failed; restart the backend to release what it holds"


class RefusedPlugin(BaseModel):
    """A package that is refused or held back, and why."""

    name: str
    reason: str


class PluginDiscoverResponse(BaseModel):
    """Response for GET /plugins/discover."""

    discovered: List[Dict[str, Any]]
    count: int
    refused: List[RefusedPlugin]


def _from_disk(loader: PluginLoader) -> Tuple[List[PluginManifest], Dict[str, str]]:
    """A fresh discovery and what it alone refuses."""
    manifests = loader.discover_plugins()
    _, refused = plan_load_order(manifests, loader.refused)
    return manifests, {**loader.refused, **refused}


def _refused_conflict(plugin_name: str, reason: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, f"Plugin {plugin_name} is refused: {reason}")


def _disabled_ancestor(
    manifest: PluginManifest, by_name: Mapping[str, PluginManifest], enabled: Collection[str]
) -> str | None:
    """The reason when a parent, or a parent's parent, has not been enabled."""
    seen: set[str] = set()
    current: PluginManifest | None = manifest
    while current is not None and current.extends != BASE_PACKAGE and current.name not in seen:
        seen.add(current.name)
        if current.extends not in enabled:
            return f"parent '{current.extends}' is disabled"
        current = by_name.get(current.extends)
    return None


async def _decided_reasons(manifests: List[PluginManifest], store: Any) -> Dict[str, str]:
    """``{name: reason}`` for the packages whose parent chain an operator has not enabled. Unreadable is no."""
    children = [m for m in manifests if m.extends != BASE_PACKAGE]
    if not children:
        return {}
    try:
        enabled = await store.enabled_names()
    except Exception as exc:  # noqa: BLE001 -- an unknown parent state keeps the child off
        logger.warning("Plugin enable state unreadable; child packages are reported as held: %r", exc)
        return {m.name: f"parent '{m.extends}' is in an unknown state" for m in children}
    by_name = {m.name: m for m in manifests}
    return {m.name: why for m in children if (why := _disabled_ancestor(m, by_name, enabled))}


async def _held_reasons(manifests: List[PluginManifest], store: Any) -> Dict[str, str]:
    """``{name: reason}`` for every package held back, as this process sees it.

    A parent an operator has not enabled, or anything it requires that is not running here.
    """
    needing = [m for m in manifests if requirements(m)]
    if not needing:
        return {}
    reasons = await _decided_reasons(manifests, store)
    try:
        enabled = await store.enabled_names()
    except Exception as exc:  # noqa: BLE001 -- the parents are already reported as unknown
        logger.warning("Plugin enable state unreadable; reporting what is loaded: %r", exc)
        enabled = None
    loaded = PluginRegistry().get_all_plugins()
    for manifest in needing:
        running = loaded.get(manifest.name)
        if manifest.name in reasons or (running is not None and running.status == PluginStatus.ENABLED):
            continue
        off = [] if enabled is None else [need for need in requirements(manifest) if need not in enabled]
        if held := hold_reason(manifest, loaded, off, absent="is not loaded"):
            reasons[manifest.name] = held[0]
    return reasons


async def enable_loaded(plugin: BasePlugin) -> None:
    """Enable a plugin the load route just loaded; 409 when its parent was switched off meanwhile (#23843).

    The caller unloads the plugin on any error, so a child is never left on under a parent that is off.
    """
    await enable_attributed(plugin)
    if not parent_active(plugin.manifest, PluginRegistry().get_all_plugins()):
        raise _refused_conflict(plugin.manifest.name, f"parent '{plugin.manifest.extends}' is disabled")


def raise_missing(loader: PluginLoader, plugin_name: str, refuse: bool = True) -> NoReturn:
    """For a name discovery did not return: 409 with the reason when its manifest was refused, else 404."""
    reason = loader.refused.get(plugin_name) if refuse else None
    if isinstance(reason, str):
        raise _refused_conflict(plugin_name, reason)
    raise HTTPException(status.HTTP_404_NOT_FOUND, f"Plugin not found: {plugin_name}")


async def _claim_fault(
    manifests: List[PluginManifest], plugin_name: str, store: Any, judge: Callable[[Collection[str]], str | None]
) -> HTTPException | None:
    """What to answer about a shared claim: 409 with *judge*'s reason, 503 when the state cannot be read, or None."""
    if plugin_name not in claimants(manifests):
        return None
    try:
        enabled = await store.enabled_names()
    except Exception as exc:  # noqa: BLE001 -- nothing is switched on, and nobody is blamed
        logger.warning("Plugin enable state unreadable; a shared claim cannot be checked: %r", exc)
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"Plugin {plugin_name}: {_CLAIM_UNCHECKED}")
    reason = judge(enabled)
    return None if reason is None else _refused_conflict(plugin_name, reason)


async def enable_claim_fault(
    manifests: List[PluginManifest], plugin_name: str, store: Any, invalid: Mapping[str, str]
) -> HTTPException | None:
    """Why the claims of *plugin_name* do not let it be enabled, read from the database now."""
    return await _claim_fault(
        manifests, plugin_name, store, lambda enabled: claim_holder(manifests, plugin_name, enabled, invalid)
    )


async def _refuse_unfit(loader: PluginLoader, plugin_name: str, store: Any) -> List[PluginManifest]:
    """409 when *plugin_name* is refused from disk, or under a parent that is not enabled.

    Returns the manifests it looked at.
    """
    manifests, refused = _from_disk(loader)
    reason = refused.get(plugin_name)
    if reason is None:
        reason = (await _decided_reasons(manifests, store)).get(plugin_name)
    if reason is not None:
        raise _refused_conflict(plugin_name, reason)
    return manifests


async def refuse_enable(loader: PluginLoader, plugin_name: str, store: Any) -> List[PluginManifest]:
    """409 when *plugin_name* cannot be enabled: unfit, or an enabled package already claims what it claims.

    Returns the manifests it looked at.
    """
    manifests = await _refuse_unfit(loader, plugin_name, store)
    if fault := await enable_claim_fault(manifests, plugin_name, store, loader.refused):
        raise fault
    return manifests


async def refuse_load(loader: PluginLoader, plugin_name: str, store: Any) -> None:
    """409 when *plugin_name* cannot be loaded here: unfit, something it requires is not running, or claimed twice."""
    manifests = await _refuse_unfit(loader, plugin_name, store)
    manifest = next((m for m in manifests if m.name == plugin_name), None)
    if manifest is None:
        return
    held = hold_reason(manifest, PluginRegistry().get_all_plugins(), (), absent="is not loaded")
    if held is not None:
        raise _refused_conflict(plugin_name, held[0])
    fault = await _claim_fault(
        manifests,
        plugin_name,
        store,
        lambda enabled: claim_refusals(manifests, enabled, loader.refused).get(plugin_name),
    )
    if fault:
        raise fault


async def discovery_listing(loader: PluginLoader, store: Any) -> PluginDiscoverResponse:
    """What ``GET /plugins/discover`` answers: the manifests, and every package refused or held with its reason."""
    manifests, refused = _from_disk(loader)
    reasons = await _held_reasons(manifests, store)
    if shared := claimants(manifests):
        try:
            reasons.update(claim_refusals(manifests, await store.enabled_names(), loader.refused))
        except Exception as exc:  # noqa: BLE001 -- say so, and name no other package
            logger.warning("Plugin enable state unreadable; shared claims are not judged: %r", exc)
            reasons.update(dict.fromkeys(shared, _CLAIM_UNCHECKED))
    reasons.update(refused)
    reasons.update(connections.refusals())  # packages that only fill connection points (#23844)
    return PluginDiscoverResponse(
        discovered=[manifest.model_dump(mode="json") for manifest in manifests],
        count=len(manifests),
        refused=[RefusedPlugin(name=name, reason=reason) for name, reason in sorted(reasons.items())],
    )


def declaring_manifest(loader: Callable[[], PluginLoader], plugin_name: str) -> PluginManifest:
    """The manifest of the loaded package *plugin_name*, else of the discovered one; 404 when there is neither.

    Not only of a loaded one: a package refused while loading has to be approvable (#17459).
    """
    if plugin := PluginRegistry().get_plugin(plugin_name):
        return plugin.manifest
    found = next((m for m in loader().discover_plugins() if m.name == plugin_name), None)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Plugin not found: {plugin_name}")
    return found


def refuse_undeclared(manifest: PluginManifest, capabilities: Collection[Any]) -> None:
    """400 for an approval of what the plugin's manifest does not ask for (#17459)."""
    if undeclared := sorted(cap.value for cap in capabilities if cap not in manifest.capabilities):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"The plugin does not declare: {', '.join(undeclared)}")
