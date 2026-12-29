# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
PluginManager Service

Application-level service that wires together PluginLoader and HookRegistry.
Handles startup discovery, ordered plugin loading, and graceful shutdown.

Issue #3278 - Plugin and extension system for third-party integrations.
"""

import asyncio
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Set

from autobot_shared.env_utils import env_float_clamped

from .base import PluginManifest, PluginRegistry, PluginStatus
from .enable_gate import EnableGate
from .hooks import HookRegistry
from .lifecycle import cleanup_failures, enable_attributed
from .loader import PluginLoader, validate_plugin_config
from .package_claims import claim_refusals
from .package_order import hold_reason, parent_active, parents_first, plan_load_order

logger = logging.getLogger(__name__)


def _empty_report() -> Dict[str, object]:
    """The load report before any start and after a shutdown."""
    return {
        "discovered": 0,
        "loaded": 0,
        "failed": [],
        "conflicts": [],
        "gated": [],
        "refused": {},
        "started": False,
        # #13677 review: `started` alone made a CRASHED discovery
        # indistinguishable from an empty tree — both reported
        # discovered=0, loaded=0, started=True. That is this issue's own
        # conflation one level up, so the outcome is its own key.
        "completed": False,
    }


#: Seconds one plugin's persisted-config lookup may take at boot before the plugin loads with defaults (#22946).
CONFIG_LOOKUP_TIMEOUT_S = env_float_clamped(
    "AUTOBOT_PLUGIN_CONFIG_LOOKUP_TIMEOUT_S", 5.0, 0.1, 60.0, positive_finite=True
)


class PluginManager:
    """
    Application-level plugin manager.

    Coordinates plugin discovery, loading, hook registration, and lifecycle
    management.  Intended as a singleton owned by the FastAPI application.
    """

    def __init__(
        self,
        plugin_dirs: List[Path] | None = None,
        credential_resolvers: Dict[str, Callable[[str], str]] | None = None,
        trusted_roots: List[Path] | None = None,
        enable_gate: EnableGate | None = None,
        config_provider: Callable[[str], Awaitable[Dict[str, Any] | None]] | None = None,
    ) -> None:
        """
        Initialize plugin manager.

        Args:
            plugin_dirs: Directories to search for plugins.  If omitted the
                         manager boots without any search paths (plugins can
                         still be loaded explicitly via ``load_plugin``).
            credential_resolvers: plugin name -> scoped resolver (#18094).
            trusted_roots: built-in plugin roots; a resolver is injected only
                           into a plugin whose real path lies under one.
            enable_gate: when given, only the plugins it admits are imported at
                         startup (#17421); the rest are discovered but never loaded.
            config_provider: plugin name -> its persisted configuration (or None), handed to the
                             plugin at startup load so a restart does not reset it (#22946).
        """
        self._enable_gate = enable_gate
        self._config_provider = config_provider
        self._gated: List[str] = []
        #: ``{name: reason}`` of the packages held back, and those held only by an operator's choice (#23843).
        self._refused: Dict[str, str] = {}
        self._held_by_choice: set[str] = set()
        #: The host's background start-retry task (#17421); cancelled by ``shutdown()``.
        self.start_retry_task: asyncio.Task[Any] | None = None
        self._loader = PluginLoader(plugin_dirs or [], credential_resolvers, trusted_roots)
        self._registry = PluginRegistry()
        self._hook_registry = HookRegistry()
        self._started = False
        # #13677: the load tally, so "is the plugin subsystem working?" is a
        # QUERY and not a log-reading exercise. A stream of per-plugin lines
        # nobody totals is why 0-of-7 and "no plugins installed" looked the same.
        # Held across the completed-check and the retry: `startup()` awaits, so
        # two concurrent retries would otherwise interleave and load twice.
        self._retry_lock = asyncio.Lock()
        self._load_report: Dict[str, object] = _empty_report()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _config_for(self, manifest: PluginManifest) -> Dict[str, Any] | None:
        """The plugin's persisted configuration for boot, or None: no provider, none saved, or it cannot be used.

        A lookup that fails, times out, returns bad JSON, or yields a config its manifest's schema now rejects
        (a schema change left it stale) never fails the plugin: it loads with defaults and a warning (#22946).
        """
        if self._config_provider is None:
            return None
        try:
            config = await asyncio.wait_for(self._config_provider(manifest.name), CONFIG_LOOKUP_TIMEOUT_S)
            if config and manifest.config_schema:
                validate_plugin_config(manifest.name, config, manifest.config_schema)
            return config
        except Exception as exc:
            logger.warning(
                "Plugin %s: stored configuration unusable at boot (%s: %s); loading with defaults",
                manifest.name,
                type(exc).__name__,
                exc,
            )
            return None

    async def _configs_for(self, manifests: List[PluginManifest]) -> Dict[str, Dict[str, Any] | None]:
        """Every plugin's boot configuration, looked up concurrently (one bounded lookup each)."""
        found = await asyncio.gather(*(self._config_for(m) for m in manifests))
        return {m.name: config for m, config in zip(manifests, found)}

    async def startup(self) -> None:
        """
        Discover and load all plugins found in the configured directories.

        Called once during application startup.  Failures for individual
        plugins are logged but do not abort startup.
        """
        if self._started:
            logger.warning("PluginManager.startup() called more than once — skipping")
            return

        # #14000: set BEFORE discovery, deliberately, and that is the wedge this
        # issue is about — a discovery that raises leaves the flag True, so every
        # later startup() is a no-op reporting success while nothing is loaded.
        # The flag stays as-is because callers rely on the idempotence contract;
        # `retry_discovery()` below is the way out, so an operator who sees the
        # #13677 report has an action that is not "restart the service".
        self._started = True
        logger.info("PluginManager: starting plugin discovery")

        # Dedupe by name. lifespan.py passes BOTH the deployed plugin root and
        # the dev fallback, which overlap — this issue's own title says
        # "discovery runs twice". Undeduped, the second registration of a
        # HEALTHY plugin raises "Plugin already registered", is swallowed, and
        # lands in `failed`: the live config reported discovered=14 with five
        # perfectly-loaded plugins named as casualties. A signal built to end a
        # misdiagnosis must not manufacture one (#13677 review).
        # The LOADER dedupes now, because it also owns `_manifest_dirs` — the map
        # that decides which code runs. Deduping in two places with opposite
        # precedence is what let one plugin's code run under another's manifest.
        discovered = self._loader.discover_plugins()
        logger.info("PluginManager: discovered %d plugin(s)", len(discovered))
        ordered = self._plan(discovered)  # #18502: what each requires comes first
        manifests = await self._admit(discovered)
        self._refuse_claims(discovered, {manifest.name for manifest in manifests})

        loaded: List[str] = []
        admitted = {manifest.name for manifest in manifests}
        failed = sorted(admitted & set(self._refused))
        configs = await self._configs_for(manifests)

        for manifest in [m for m in ordered if m.name in admitted and m.name not in self._refused]:
            await self._start_one(manifest, configs[manifest.name], loaded, failed)

        self._record_load_report(discovered, loaded, failed)

        await self._hook_registry.call_hook("on_startup")
        logger.info(
            "PluginManager: startup complete — %d plugin(s) active",
            len(self._registry.get_enabled_plugins()),
        )

    def _plan(self, discovered: List[PluginManifest]) -> List[PluginManifest]:
        """The load order; what the manifests alone refuse is recorded and logged, one line each."""
        ordered, refused = plan_load_order(discovered, self._loader.refused)
        self._refused = {**self._loader.refused, **refused}
        self._held_by_choice = set()
        for name, reason in sorted(self._refused.items()):
            logger.error("PluginManager: plugin '%s' refused: it %s", name, reason)
        return ordered

    def _refuse_claims(self, discovered: List[PluginManifest], enabled: Set[str]) -> None:
        """Enabled packages claiming one ``owns`` entry are all refused, with what needs them (#23843)."""
        for name, reason in sorted(claim_refusals(discovered, enabled, self._loader.refused).items()):
            self._refused[name] = reason
            logger.error("PluginManager: plugin '%s' refused: it %s", name, reason)

    def _hold(self, manifest: PluginManifest, failed: List[str]) -> bool:
        """Hold *manifest* back when something it requires is not running; True when held."""
        off = set(self._gated) | self._held_by_choice
        held = hold_reason(manifest, self._registry.get_all_plugins(), off)
        if held is None:
            return False
        reason, by_choice = held
        self._refused[manifest.name] = reason
        if by_choice:
            self._held_by_choice.add(manifest.name)
        else:
            failed.append(manifest.name)
        logger.warning("PluginManager: plugin '%s' held back: %s", manifest.name, reason)
        return True

    async def _dropped_for_parent(self, manifest: PluginManifest, failed: List[str]) -> bool:
        """Unload a child whose parent was switched off while it loaded and enabled (#23843); True when dropped."""
        if parent_active(manifest, self._registry.get_all_plugins()):
            return False
        await self._loader.unload_plugin(manifest.name)
        if not self._hold(manifest, failed):  # the parent is back on, but the child is no longer registered
            self._refused[manifest.name] = f"parent '{manifest.extends}' was switched off while it was starting"
            failed.append(manifest.name)
        return True

    async def _start_one(
        self, manifest: PluginManifest, config: Dict[str, Any] | None, loaded: List[str], failed: List[str]
    ) -> None:
        """Load and enable one admitted package, adding its name to *loaded* or *failed*."""
        # #14000 review: `PluginRegistry._plugins` is a process-wide class
        # attribute, shared with the live `POST /plugins/{name}/load` route,
        # and `load_plugin` runs `initialize()` BEFORE `register()` — so the
        # duplicate check fires only after every side effect has happened.
        # Re-initialising a live plugin appends its hook callbacks a second
        # time (HookRegistry is also a singleton and does not dedupe), leaks
        # the discarded instance, and then reports a working plugin as
        # failed. Skipping here is what makes a retry safe, and it fixes the
        # same latent hazard in a plain second startup().
        if self._registry.get_plugin(manifest.name):
            loaded.append(manifest.name)
            logger.info("PluginManager: '%s' is already registered — not re-initialising", manifest.name)
            return
        if self._hold(manifest, failed):
            return
        try:
            if not await self._still_admitted(manifest.name):
                return
            plugin = await self._loader.load_plugin(manifest, config)
            if plugin and not await self._still_admitted(manifest.name):
                await self._loader.unload_plugin(manifest.name)  # disabled while it loaded (#17421)
            elif plugin:
                await enable_attributed(plugin)
                if await self._dropped_for_parent(manifest, failed):
                    return
                loaded.append(manifest.name)
                logger.info("PluginManager: loaded and enabled '%s' v%s", manifest.name, manifest.version)
            else:
                # #13677: load_plugin returns None far more often than it
                # raises, and this branch logged NOTHING — the loader's own
                # error was the only trace, and it names a module rather than
                # a plugin. Six of seven core plugins failed exactly here.
                failed.append(manifest.name)
                logger.error(
                    "PluginManager: plugin '%s' did not load (entry point %s)", manifest.name, manifest.entry_point
                )
        except Exception as exc:  # noqa: BLE001
            failed.append(manifest.name)
            logger.error("PluginManager: failed to load plugin '%s': %s", manifest.name, exc, exc_info=True)

    async def _admit(self, discovered: List[PluginManifest]) -> List[PluginManifest]:
        """The discovered plugins an operator has enabled; the rest are never imported (#17421)."""
        if self._enable_gate is None:
            return discovered
        admitted = await self._enable_gate.admit(discovered, dict(self._loader._manifest_dirs))
        kept = {m.name for m in admitted}
        self._gated = sorted(m.name for m in discovered if m.name not in kept)
        if self._gated:
            logger.info("PluginManager: %d plugin(s) not enabled, not imported: %s", len(self._gated), self._gated)
        return admitted

    async def _still_admitted(self, name: str) -> bool:
        """False when the gate says an operator disabled *name* after admission; it is then gated, not loaded."""
        if self._enable_gate is None or await self._enable_gate.still_admitted(name):
            return True
        if name not in self._gated:
            self._gated = sorted([*self._gated, name])
        logger.info("PluginManager: '%s' was disabled during startup; not loaded", name)
        return False

    def get_gated_plugins(self) -> List[str]:
        """Discovered plugins held back because no operator has enabled them (#17421)."""
        return list(self._gated)

    async def shutdown(self) -> None:
        """
        Disable and unload all active plugins.

        Called during application shutdown.  Errors are logged and do not
        prevent other plugins from shutting down.
        """
        if self.start_retry_task is not None:
            self.start_retry_task.cancel()
            self.start_retry_task = None
        await self._hook_registry.call_hook("on_shutdown")

        running = self._registry.get_all_plugins()
        for name in reversed(parents_first(plugin.manifest for plugin in running.values())):  # children first
            try:
                await self._loader.unload_plugin(name)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "PluginManager: error unloading plugin '%s': %s",
                    name,
                    exc,
                    exc_info=True,
                )

        self._started = False
        # #13677: reset the tally too — after shutdown the previous run's counts would
        # describe a subsystem that is no longer running, and "loaded 5 of 7"
        # from a dead manager is worse than no answer.
        self._load_report = _empty_report()
        logger.info("PluginManager: shutdown complete")

    # ------------------------------------------------------------------
    # Accessors
    # ------------------------------------------------------------------

    @property
    def started(self) -> bool:
        """True from ``startup()`` until ``shutdown()``, including a start that failed and awaits a retry."""
        return self._started

    @property
    def hook_registry(self) -> HookRegistry:
        """Return the shared HookRegistry."""
        return self._hook_registry

    @property
    def plugin_registry(self) -> PluginRegistry:
        """Return the shared PluginRegistry."""
        return self._registry

    def _record_load_report(self, manifests: List, loaded: List[str], failed: List[str]) -> None:
        """Emit the `loaded N of M` summary and store it for querying (#13677).

        The per-plugin lines above are necessary and not sufficient: nothing
        totalled them, so a run where every plugin failed produced the same
        shape of output as a healthy one — and a host with no plugins installed
        produced the same shape as a host where all seven were broken.

        Total failure is logged at CRITICAL rather than ERROR because it is a
        different condition: not "a plugin is broken" but "the plugin subsystem
        delivered nothing", which is invisible in every other signal.
        """
        self._load_report = {
            "discovered": len(manifests),
            "loaded": len(loaded),
            "failed": sorted(failed),
            # set(): three dirs claiming one name appended twice, so a check doing
            # len(conflicts) read two shadowed plugins where there is one.
            # Direct attribute access, not getattr-with-default: a duck-typed
            # loader missing it would have rendered as a clean "no conflicts".
            "conflicts": sorted(set(self._loader.name_conflicts)),
            # #17421: discovered but not imported because no operator enabled them -- neither loaded nor failed.
            "gated": list(self._gated),
            "refused": dict(sorted(self._refused.items())),  # #23843: why each held-back package is held
            "started": True,
            "completed": True,
        }

        if not manifests:
            logger.info("PluginManager: no plugins discovered — nothing to load")
            return

        if not loaded and len(set(self._gated) | self._held_by_choice) < len(manifests):
            logger.critical(
                "PluginManager: loaded 0 of %d plugin(s) — the plugin subsystem is " "delivering nothing. Failed: %s",
                len(manifests),
                ", ".join(sorted(failed)) or "unknown",
            )
            return

        level = logger.warning if failed else logger.info
        level(
            "PluginManager: loaded %d of %d plugin(s)%s",
            len(loaded),
            len(manifests),
            f" — failed: {', '.join(sorted(failed))}" if failed else "",
        )

    async def retry_discovery(self) -> Dict[str, Any]:
        """Re-run discovery after a crashed startup, and report what happened.

        #14000: `startup()` marks itself started before discovery runs, so a
        crash there wedges the manager permanently — no plugins, a flag saying
        startup succeeded, and no way back short of a process restart. #13677
        made that state *visible* (`completed: False`); this makes it
        recoverable.

        Refuses when the previous run completed, because re-importing modules
        that already registered their plugins raises "Plugin already
        registered" and would turn a healthy manager into a broken one — the
        exact failure #13677's dedupe work exists to prevent.

        Returns:
            The load report for the new attempt, or the existing one unchanged
            when there was nothing to recover.
        """
        async with self._retry_lock:
            # Direct indexing, not .get(): the key is set in __init__,
            # _record_load_report and shutdown(), so a default here would only
            # ever hide a rename — the same argument as the conflicts copy above.
            if self._load_report["completed"]:
                logger.info("PluginManager.retry_discovery(): last startup completed — nothing to retry")
                return self.get_load_report()
            if not self._started:
                # shutdown() also leaves completed=False. Retrying there would
                # resurrect a manager the caller deliberately stopped — and
                # "crashed" vs "cleanly shut down" is exactly the conflation
                # #13677 removed one level up.
                logger.info("PluginManager.retry_discovery(): manager is not started — nothing to retry")
                return self.get_load_report()

            logger.warning("PluginManager.retry_discovery(): re-running discovery after an incomplete startup")
            self._started = False
            await self.startup()
            return self.get_load_report()

    def get_load_report(self) -> Dict[str, object]:
        """Return the startup load tally.

        The umbrella (#13852) asks that a service which is running but not
        working be distinguishable by something a check can QUERY. A log line
        does not satisfy that; this does.
        """
        report = dict(self._load_report)
        # Copy the list too: `dict()` is shallow, so a caller appending to
        # report["failed"] was mutating the manager's own tally.
        failed = self._load_report.get("failed", [])
        report["failed"] = list(failed) if isinstance(failed, list) else []
        # `started` is derived (the manager IS running); `completed` stays
        # stored. Deriving both made a crashed discovery report exactly like an
        # empty tree — the conflation this issue exists to remove.
        report["started"] = self._started
        conflicts = self._load_report.get("conflicts", [])
        report["conflicts"] = list(conflicts) if isinstance(conflicts, list) else []
        refused = self._load_report.get("refused", {})
        report["refused"] = dict(refused) if isinstance(refused, dict) else {}
        if failures := cleanup_failures():
            report["cleanup_failures"] = failures  # #18023: only when a plugin reported one
        return report

    def get_plugin_status(self) -> Dict[str, str]:
        """Return a mapping of plugin name → status string."""
        return {name: plugin.status.value for name, plugin in self._registry.get_all_plugins().items()}

    def is_enabled(self, plugin_name: str) -> bool:
        """Return True if the named plugin is in ENABLED state."""
        plugin = self._registry.get_plugin(plugin_name)
        return plugin is not None and plugin.status == PluginStatus.ENABLED
