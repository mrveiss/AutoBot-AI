# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Plugin Loader

Dynamic plugin discovery and loading system.

Issue #730 - Plugin SDK for extensible tool architecture.
Issue #6970 - Validate declared hooks against HOOK_REGISTRY on load.
Issue #6971 - Raise PluginLoadError for missing required env vars.
Issue #10294 - File-path fallback for hyphenated core-plugin directories.
Issue #11522 - Validate config_schema (JSON Schema Draft 2020-12) and config at load.
"""

import importlib
import importlib.util
import json
import logging
import os
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Tuple, Type

from autobot_shared.plugin_attribution import registering_for_plugin
from autobot_shared.testfile_names import is_test_filename

from .base import BasePlugin, PluginLoadError, PluginManifest, PluginRegistry, PluginStatus
from .credential_binding import bound_resolver
from .hooks import validate_hook_names
from .lifecycle import RestartRequired, initialize_attributed, reverse_registrations, rollback_failed_load
from .registry import get_registry

if TYPE_CHECKING:
    import jsonschema  # noqa: F401  # forward-ref for string annotations only

logger = logging.getLogger(__name__)

#: Entry points whose file was executed once and failed. The first failure is final: nothing executes that
#: file again in this process (#22946), the same rule ``llm_shared.torch_loader`` applies to heavy imports.
_FAILED_FILE_LOADS: Dict[str, Exception] = {}


def _entry_module_missing(exc: ModuleNotFoundError, entry_point: str) -> bool:
    """True when the entry module (or a parent package of it) is what was not found, so no file ran."""
    name = exc.name or ""
    return bool(name) and (entry_point == name or entry_point.startswith(name + "."))

# #17138: jsonschema is imported lazily, inside the two functions below, not
# at module level. This module is reached from api/secrets.py's import graph
# (middleware/__init__.py -> plugin_sdk/__init__.py -> loader.py), so a
# module-level `import jsonschema` landed on every caller of ANYTHING in
# `middleware`, whether or not it ever loads or validates a plugin.


def _validate_config_schema(plugin_name: str, config_schema: Dict[str, Any]) -> None:
    """Raise PluginLoadError if config_schema is not a valid JSON Schema Draft 2020-12.

    Issue #11522 — structural validation at load time.
    """
    import jsonschema  # noqa: F811

    try:
        jsonschema.Draft202012Validator.check_schema(config_schema)
    except jsonschema.SchemaError as exc:
        raise PluginLoadError(
            f"Plugin '{plugin_name}': config_schema is not valid JSON Schema " f"(Draft 2020-12): {exc.message}"
        ) from exc


def _validate_config_against_schema(
    plugin_name: str,
    config: Dict[str, Any],
    config_schema: Dict[str, Any],
) -> None:
    """Raise PluginLoadError if config does not conform to config_schema.

    Issue #11522 — field-level error detail on non-conforming config.
    """
    import jsonschema  # noqa: F811

    validator = jsonschema.Draft202012Validator(config_schema)
    errors = list(validator.iter_errors(config))
    if not errors:
        return

    # Value-free, field-level messages: name the field and the violated
    # constraint but never echo the submitted value (#11522 review m-4) —
    # these strings surface in HTTP 422 responses via validate_plugin_config.
    def _fmt(err: "jsonschema.ValidationError") -> str:
        path = ".".join(str(p) for p in err.path) or "<root>"
        if err.validator == "required":
            # 'required' messages name schema-declared fields, never submitted
            # values — keep them for actionable diagnostics.
            return f"  - {path}: {err.message}"
        return f"  - {path}: violates '{err.validator}' constraint"

    field_messages = [_fmt(err) for err in errors]
    raise PluginLoadError(
        f"Plugin '{plugin_name}': config does not conform to config_schema:\n" + "\n".join(field_messages)
    )


def validate_plugin_config(plugin_name: str, config: Dict[str, Any], config_schema: Dict[str, Any]) -> None:
    """Public seam: validate a plugin *config* against its *config_schema*.

    For use outside the SDK (e.g. the plugin-manager API config-update path).
    The schema itself is already structurally validated at plugin load time,
    so only config conformance is checked here.  Raises PluginLoadError with
    field-level, value-free messages.
    """
    if not config_schema:
        return
    _validate_config_against_schema(plugin_name, config, config_schema)


def _module_is_importable(module_name: str) -> bool:
    """True if ``module_name`` resolves to an importable module (#13966).

    Takes a MODULE name, not a distribution name — `pillow` is installed but
    imports as `PIL`, so the manifest must say `PIL`.

    Note that for a dotted name this DOES import the parent packages, because
    `find_spec("a.b")` must import `a` to find `b`. Third-party `__init__` code
    therefore executes during a dependency check, and it can raise anything at
    all — so every Exception means "not importable" rather than propagating out
    of discovery, where it would produce the #14000 wedge.
    """
    try:
        return importlib.util.find_spec(module_name) is not None
    except Exception:  # noqa: BLE001 — a third-party __init__ may raise anything
        return False


def is_non_production_module(name: str) -> bool:
    """True for package modules that must never be imported at plugin-load time.

    Importing the package's own tests drags pytest into the production process
    (~100ms), and where pytest is absent the import fails, is swallowed, and — because
    failed imports are not cached — retries for every plugin on every startup. The canonical test-file
    name rule decides (#21078); see `non_production_module_21078_test.py` for what it adds.
    """
    return is_test_filename(f"{name}.py", include_js=False)


def canonicalise_plugin_sdk() -> List[str]:
    """Make ``plugin_sdk.*`` and ``autobot_shared.plugin_sdk.*`` the SAME modules (#13677).

    `docs/developer/PLUGIN_SDK.md` tells plugin authors to write
    ``from plugin_sdk.base import BasePlugin``, and every core plugin does. That
    bare name resolves — autobot_shared is installed editable and exposes
    ``plugin_sdk`` as a second top-level package over the same source — but it
    resolves to a SECOND set of module objects, so
    ``plugin_sdk.base.BasePlugin`` and ``autobot_shared.plugin_sdk.base.BasePlugin``
    are different classes.

    The loader checks ``issubclass(attr, BasePlugin)`` against the canonical one,
    so a plugin subclassing the documented one fails the check and the loader
    reports "No plugin class found in module" — for a class sitting right there
    in the module it just imported. Six of seven core plugins failed this way,
    and the message sends the reader hunting for the wrong thing.

    Aliasing the parent alone is not enough: a later ``import plugin_sdk.base``
    would load a fresh module object from the canonical path and reintroduce the
    split. Every submodule is aliased too.

    Returns the names bound, for logging.
    """
    import pkgutil
    import sys

    import autobot_shared.plugin_sdk as canonical

    bound: List[str] = []
    prefix = "autobot_shared.plugin_sdk."

    # Submodules FIRST, parent last. Binding the parent first means any submodule
    # imported during this loop that does `from plugin_sdk.X import ...` loads a
    # fresh X from the canonical path AND sets it as an attribute on the parent —
    # which is by then the canonical package. Repairing sys.modules afterwards
    # does not repair that attribute, so `autobot_shared.plugin_sdk.registry`
    # ended up holding a SECOND Registry class with its own singleton, undoing
    # what #11636 fixed (#13677 review).
    for _finder, name, _ispkg in pkgutil.iter_modules(canonical.__path__):
        if is_non_production_module(name):
            continue

        alias = f"plugin_sdk.{name}"
        full = f"{prefix}{name}"
        module = sys.modules.get(full)
        if module is None:
            try:
                module = importlib.import_module(full)
            except Exception as exc:  # noqa: BLE001 - a broken submodule must not stop the rest
                logger.debug("plugin_sdk canonicalisation skipped %s: %s", full, exc)
                continue
        if sys.modules.get(alias) is not module:
            sys.modules[alias] = module
            bound.append(alias)
        # Re-assert the parent attribute: an import during this loop may have
        # replaced it with a duplicate module object.
        setattr(canonical, name, module)

    if sys.modules.get("plugin_sdk") is not canonical:
        sys.modules["plugin_sdk"] = canonical
        bound.append("plugin_sdk")

    return bound


class PluginLoader:
    """
    Plugin discovery and loading system.

    Discovers plugins from filesystem, loads manifests, and instantiates plugins.
    """

    def __init__(
        self,
        plugin_dirs: List[Path] | None = None,
        credential_resolvers: Dict[str, Callable[[str], str]] | None = None,
        trusted_roots: List[Path] | None = None,
    ) -> None:
        """Search ``plugin_dirs``; ``credential_resolvers`` reach only plugins under ``trusted_roots`` (#18094)."""
        self.plugin_dirs = plugin_dirs or []
        self.credential_resolvers = credential_resolvers or {}
        self.trusted_roots = trusted_roots or []
        self.registry = PluginRegistry()
        # Maps plugin name -> directory containing its plugin.json (set during discover_plugins)
        self._manifest_dirs: Dict[str, Path] = {}
        #: Plugin names claimed by more than one directory (#13677 review).
        self.name_conflicts: List[str] = []

    def discover_plugins(self) -> List[PluginManifest]:
        """
        Discover all plugins in configured directories.

        Returns:
            List of plugin manifests found
        """
        manifests = []
        # name -> resolved dir of the manifest we KEPT. Deduping here rather than
        # in the caller is the point: `_manifest_dirs` decides which code runs and
        # the manifest list decides what is registered, so they must agree. When
        # they disagreed — manifest first-wins in the caller, directory last-wins
        # here — two plugins sharing a name ran one's CODE under the other's
        # MANIFEST, and the load report called it healthy (#13677 review).
        self.name_conflicts = []
        # Reset with them: never cleared, `_manifest_dirs` became a superset of
        # the manifest list across repeated calls (the /plugins/discover admin
        # endpoint calls this on a module-level singleton), re-establishing the
        # very "these two must agree" invariant this method exists to enforce.
        self._manifest_dirs = {}
        kept_dirs: Dict[str, Path] = {}

        for plugin_dir in self.plugin_dirs:
            if not plugin_dir.exists():
                logger.warning("Plugin directory does not exist: %s", plugin_dir)
                continue

            # Look for plugin.json files
            for manifest_file in plugin_dir.rglob("plugin.json"):
                try:
                    with open(manifest_file, "r", encoding="utf-8") as f:
                        data = json.load(f)

                    manifest = PluginManifest(**data)

                    # #14280: only `kind="plugin"` belongs to this loader; `extension`/`skill`
                    # manifests document components of other subsystems. Skipping them here
                    # keeps the #13677 load tally honest (they would otherwise count as
                    # load FAILURES) and stops non-plugin modules being imported as BasePlugin.
                    if manifest.kind != "plugin":
                        logger.debug(
                            "Skipping non-plugin manifest %s (kind=%r) at %s — " "not this loader's territory",
                            manifest.name,
                            manifest.kind,
                            manifest_file,
                        )
                        continue

                    here = manifest_file.parent.resolve()
                    already = kept_dirs.get(manifest.name)
                    if already is not None:
                        if already == here:
                            # The same plugin reached twice through overlapping
                            # plugin_dirs — benign, and the common case: lifespan
                            # passes the deployed root AND the dev fallback.
                            logger.debug(
                                "Plugin %s already discovered at %s — ignoring duplicate path",
                                manifest.name,
                                here,
                            )
                        else:
                            # Genuinely different plugins claiming one name. First
                            # wins, as before; what changes is that it is no longer
                            # silent.
                            self.name_conflicts.append(manifest.name)
                            logger.warning(
                                "Plugin name conflict: %r found at BOTH %s and %s — "
                                "keeping the first; the second is ignored entirely, "
                                "including its code",
                                manifest.name,
                                already,
                                here,
                            )
                        continue

                    kept_dirs[manifest.name] = here
                    # Remember where on disk this plugin lives (needed for file-path fallback)
                    self._manifest_dirs[manifest.name] = here
                    manifests.append(manifest)
                    logger.info("Discovered plugin: %s v%s", manifest.name, manifest.version)

                except Exception as e:
                    logger.error(
                        "Failed to load manifest %s: %s",
                        manifest_file,
                        e,
                        exc_info=True,
                    )

        return manifests

    async def load_plugin(self, manifest: PluginManifest, config: Dict | None = None) -> BasePlugin | None:
        """
        Load a plugin from its manifest.

        Args:
            manifest: Plugin manifest
            config: Plugin configuration

        Returns:
            Loaded plugin instance or None on failure
        """
        registered = manifest_registered = False
        try:
            if not self._preflight(manifest, config):
                return None
            if self.registry.get_plugin(manifest.name):  # a duplicate must not construct under the live plugin's name
                logger.warning("Plugin %s is already loaded; not loading it again", manifest.name)
                return None

            # Import plugin module — pass on-disk directory for file-path fallback (#10294)
            plugin_dir = self._manifest_dirs.get(manifest.name)
            # Module-scope and constructor registrations are attributed to the plugin (#19302).
            with registering_for_plugin(manifest.name):
                plugin_class = self._import_plugin_class(manifest.entry_point, plugin_dir)
                plugin = plugin_class(manifest, config) if plugin_class else None
            if plugin is None:
                return None

            # Registered (UNLOADED, so inactive) before initialize(): its callbacks wait for ENABLED (#19302).
            self.registry.register(plugin)
            registered = True
            plugin.credential_resolver = bound_resolver(
                manifest.name, plugin_dir, self.credential_resolvers, self.trusted_roots
            )
            await initialize_attributed(plugin)  # its tools are recorded for host-side reversal (#19302)
            plugin.status = PluginStatus.LOADED
            get_registry().register(manifest)
            manifest_registered = True
            logger.info("Loaded plugin: %s v%s", manifest.name, manifest.version)
            return plugin

        except Exception as e:
            logger.error("Failed to load plugin %s: %s", manifest.name, e, exc_info=True)
            rollback_failed_load(self.registry, get_registry, manifest.name, registered, manifest_registered)
            return None

    def _preflight(self, manifest: PluginManifest, config: Dict | None) -> bool:
        """The checks that run before any plugin code is imported; False when a dependency is missing."""
        missing_deps = self._check_dependencies(manifest)
        if missing_deps:
            logger.error("Cannot load plugin %s: missing dependencies %s", manifest.name, missing_deps)
            return False
        if manifest.hooks:  # GH#6970
            validate_hook_names(manifest.hooks, plugin_name=manifest.name)
        missing_required, missing_optional = self._check_required_env(manifest)  # GH#6971
        if missing_required:
            raise PluginLoadError(
                f"Cannot load plugin '{manifest.name}': required env vars not set: {missing_required}"
            )
        if missing_optional:
            logger.info("Plugin %s loaded with optional env vars unset: %s", manifest.name, missing_optional)
        if manifest.config_schema:  # GH#11522: validate config_schema and supplied config at load time
            _validate_config_schema(manifest.name, manifest.config_schema)
            if config:
                _validate_config_against_schema(manifest.name, config, manifest.config_schema)
        return True

    async def unload_plugin(self, name: str) -> bool:
        """Unload a plugin; True if it was unloaded. A raising shutdown() still leaves nothing registered (#19302)."""
        try:
            plugin = self.registry.get_plugin(name)
            if not plugin:
                logger.warning("Plugin not found: %s", name)
                return False

            try:
                await plugin.shutdown()
            finally:
                plugin.status = PluginStatus.UNLOADED
                try:
                    reverse_registrations(name)
                finally:  # the registries are cleared even when reversal itself raises
                    self.registry.unregister(name)
                    get_registry().unregister(name)

            logger.info("Unloaded plugin: %s", name)
            return True

        except Exception as e:
            logger.error("Failed to unload plugin %s: %s", name, e, exc_info=True)
            return False

    async def reload_plugin(self, name: str) -> bool:
        """Ask for a plugin's code to be reloaded (#22946).

        Nothing is re-imported in this process: a module never executes twice. Raises ``RestartRequired``
        for a loaded plugin, which the host answers by restarting its workers; returns False for an
        unknown plugin.
        """
        if not self.registry.get_plugin(name):
            logger.warning("Plugin not found: %s", name)
            return False
        raise RestartRequired(name)

    def _check_dependencies(self, manifest: PluginManifest) -> List[str]:
        """
        Check that required plugins are loaded and required modules importable.

        #13966: `dependencies` was resolved against the plugin registry only, so
        a pip distribution name could never be satisfied no matter what was
        installed — `telemetry-prompt-middleware` declared `aiohttp` and was
        structurally unloadable, failing with a message that reads like a
        missing plugin. The manifest field is documented as "Required plugin
        names", so the checker matched the schema; the author's intent had
        nowhere to go. `python_dependencies` is that somewhere.

        Args:
            manifest: Plugin manifest

        Returns:
            List of missing dependency names, prefixed so the two kinds are
            distinguishable in the error — the old message named a module and
            left the operator looking for a plugin.
        """
        missing = []
        for dep in manifest.dependencies:
            if not self.registry.get_plugin(dep):
                missing.append(f"plugin:{dep}")
        for module in manifest.python_dependencies:
            if not _module_is_importable(module):
                missing.append(f"python:{module}")
        return missing

    def _check_required_env(self, manifest: PluginManifest) -> Tuple[List[str], List[str]]:
        """
        Check which env vars declared by the manifest are unset.

        Returns:
            Tuple of (missing_required, missing_optional) env var names.
            An env var set to an empty string is treated as missing.
        """
        missing_required: List[str] = []
        missing_optional: List[str] = []
        for env in manifest.required_env:
            if not os.environ.get(env.name):
                if env.required:
                    missing_required.append(env.name)
                else:
                    missing_optional.append(env.name)
        return missing_required, missing_optional

    def get_env_status(self, plugin_name: str) -> Dict[str, Dict[str, object]] | None:
        """
        Return per-env-var configuration status for a loaded plugin.

        SECURITY: response NEVER contains env var values, only the
        configured/missing boolean and the manifest metadata.

        Args:
            plugin_name: Name of a loaded plugin

        Returns:
            Dict mapping env-var name to status dict, or None if the
            plugin is not loaded.
        """
        plugin = self.registry.get_plugin(plugin_name)
        if plugin is None:
            return None
        return {
            env.name: {
                "configured": bool(os.environ.get(env.name)),  # ssot-config-exempt: dynamic env var name
                "secret": env.secret,
                "required": env.required,
                "description": env.description,
                "docs_url": env.docs_url,
                "obtain_steps": list(env.obtain_steps),
            }
            for env in plugin.manifest.required_env
        }

    def _import_plugin_class(self, entry_point: str, plugin_dir: Path | None = None) -> Type[BasePlugin] | None:
        """
        Import plugin class from entry point.

        Tries ``importlib.import_module(entry_point)`` first.  When that raises
        ``ModuleNotFoundError`` (e.g. core-plugins whose hyphenated directory is not
        importable as a Python package -- GH#10294), falls back to loading the
        ``main.py`` from the plugin's on-disk directory via
        ``importlib.util.spec_from_file_location``, mirroring the approach used in
        ``autobot-backend/api/_video_providers_loader.py``.

        Args:
            entry_point: Python module path (e.g., 'plugins.core_plugins.image_generation_plugin.main')
            plugin_dir:  Directory that contains plugin.json -- used for the file-path fallback.

        Returns:
            Plugin class or None on failure
        """
        # #13677: bind the documented `plugin_sdk.*` names to the canonical
        # modules BEFORE the plugin imports them, so the class it subclasses is
        # the one this loader will test against.
        bound = canonicalise_plugin_sdk()
        if bound:
            logger.debug("Canonicalised plugin_sdk aliases: %s", bound)

        module = None

        try:
            module = importlib.import_module(entry_point)
        except ModuleNotFoundError as exc:
            if not _entry_module_missing(exc, entry_point):
                logger.error("Plugin module %s failed inside its own import: %s", entry_point, exc)
                return None  # the file was found and ran once; a second execution would repeat its effects
            logger.debug(
                "importlib.import_module(%r) failed (%s); attempting file-path fallback",
                entry_point,
                exc,
            )
            module = self._import_from_file(entry_point, plugin_dir)

        if module is None:
            logger.error("Failed to import plugin module: %s", entry_point)
            return None

        # Look for Plugin class or class with 'Plugin' suffix
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if isinstance(attr, type) and issubclass(attr, BasePlugin) and attr is not BasePlugin:
                return attr

        logger.error("No plugin class found in module: %s", entry_point)
        return None

    def _import_from_file(self, entry_point: str, plugin_dir: Path | None) -> ModuleType | None:
        """
        File-path fallback for plugins whose directory name is not importable
        (e.g. ``core-plugins/image-generation-plugin`` -- hyphen prevents normal import).

        Resolves ``main.py`` relative to *plugin_dir* (preferred) or by translating
        the underscored entry-point path back to the hyphenated on-disk path inside
        any configured plugin_dirs.  Registers the module under *entry_point* in
        ``sys.modules`` so intra-plugin relative imports and dataclasses resolve.

        GH#10294 -- mirrors ``autobot-backend/api/_video_providers_loader.py``.
        """
        import sys

        # Candidate file paths, most-canonical first.
        candidates: List[Path] = []

        # The module filename is the entry point's LAST segment, not always
        # "main". telemetry-prompt-middleware declares
        # `...telemetry_prompt_middleware.plugin` and ships plugin.py, so a
        # hardcoded main.py could never find it (#10294).
        module_filename = f"{entry_point.rsplit('.', 1)[-1]}.py"

        # 1. Use the stored manifest directory directly (most reliable).
        if plugin_dir is not None:
            candidates.append(plugin_dir / module_filename)

        # 2. Derive the path from the entry_point by mapping underscores -> hyphens
        #    for each segment, then looking inside every configured plugin_dir.
        #    entry_point like "plugins.core_plugins.image_generation_plugin.main"
        #    -> segments ["plugins", "core_plugins", "image_generation_plugin", "main"]
        #    -> on-disk path: <plugin_root>/core-plugins/image-generation-plugin/main.py
        parts = entry_point.split(".")
        # Drop the leading "plugins" segment and the trailing "main" module name.
        inner_parts = parts[1:-1] if len(parts) >= 3 else parts[:-1]
        hyphenated_parts = [p.replace("_", "-") for p in inner_parts]
        rel_path = Path(*hyphenated_parts) / module_filename if hyphenated_parts else None

        for base_dir in self.plugin_dirs:
            if rel_path is not None:
                candidates.append(base_dir / rel_path)

        if entry_point in _FAILED_FILE_LOADS:
            logger.error("Plugin module %r failed to load once; not executing it again", entry_point)
            return None
        for path in candidates:
            if not path.exists():
                continue
            try:
                spec = importlib.util.spec_from_file_location(entry_point, path)
                if spec is None or spec.loader is None:
                    continue
                module = importlib.util.module_from_spec(spec)
                # #10294: locating the file was never the whole problem. The
                # module's OWN imports reference `plugins.core_plugins.*`, and
                # those parent packages exist in no sys.modules, so exec_module
                # raised ModuleNotFoundError even though the right file had been
                # found — which read as "the fallback failed to load the file".
                self._synthesise_parent_packages(entry_point, path)
                # Register before exec so intra-plugin dataclasses/relative refs resolve.
                sys.modules[entry_point] = module
                spec.loader.exec_module(module)  # type: ignore[union-attr]
                logger.info("Loaded plugin module %r from %s (file-path fallback)", entry_point, path)
                return module
            except Exception as exc:
                logger.warning("File-path fallback failed for %r at %s: %s", entry_point, path, exc)
                _FAILED_FILE_LOADS[entry_point] = exc
                sys.modules[entry_point] = None  # the import system's marker for "failed, do not import again"
                return None

        return None

    def _synthesise_parent_packages(self, entry_point: str, module_path: Path) -> List[str]:
        """Make `plugins.core_plugins.<name>` importable for the plugin's own imports.

        The entry point is a dotted path whose packages do not exist on disk
        under those names — `core_plugins` is the directory `core-plugins`, and
        neither carries an ``__init__.py``. A plugin that imports its own
        siblings by absolute path therefore fails at ``exec_module`` even when
        the loader has located exactly the right file (#10294).

        Each parent gets a namespace module whose ``__path__`` points at the
        matching real directory, walked up from the module file so the hyphen /
        underscore mapping never has to be guessed.

        Returns the names created, so a failed exec can withdraw them rather
        than leave half a package tree behind for the next import to trip on.
        """
        import sys

        parents = entry_point.split(".")[:-1]
        if not parents:
            return []

        # Walk up from the module's own directory: the innermost package is the
        # plugin dir, its parent is core-plugins, and so on.
        directories: List[Path] = []
        current = module_path.parent
        for _ in parents:
            directories.append(current)
            current = current.parent
        directories.reverse()

        created: List[str] = []
        for depth, _part in enumerate(parents):
            name = ".".join(parents[: depth + 1])
            if name in sys.modules:
                continue
            package = ModuleType(name)
            package.__path__ = [str(directories[depth])]  # type: ignore[attr-defined]
            package.__package__ = name
            sys.modules[name] = package
            created.append(name)

        if created:
            logger.debug("Synthesised namespace packages for %s: %s", entry_point, created)
        return created

    def get_loaded_plugins(self) -> Dict[str, BasePlugin]:
        """Get all loaded plugins."""
        return self.registry.get_all_plugins()

    def get_plugin_info(self, name: str) -> Dict | None:
        """Get plugin information."""
        plugin = self.registry.get_plugin(name)
        return plugin.get_info() if plugin else None
