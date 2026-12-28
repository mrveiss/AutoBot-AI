#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Synchronous operations for unified config manager.
"""

import logging  # stdlib: avoids deadlock — config is on the logging-manager init path (GH#7765 pattern)
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Iterator, Sequence

import yaml

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from config.loader import REPAIRED_SINCE_LOAD, ConfigFileUnloadableError, require_loadable
from config.settings_merge import file_with_changes, leaf_paths, refuse_yaml_credential_loss, save_changes

logger = logging.getLogger(__name__)

_LOCK_CREATION = threading.Lock()


def reload_if_repaired(manager: Any, path: Path | None = None) -> bool:
    """Load the configuration now if memory missed *path*, so defaults never replace the file (#23738).

    *path* is config.yaml unless given. Call before the content to write is built, under the YAML file lock when
    writing that file. Returns True when it reloaded.

    Raises:
        ConfigFileUnloadableError: a file still cannot be loaded, or values set but not saved would be
            dropped by the reload (the next read reloads, and the change can then be made again)
    """
    path = path or getattr(manager, "base_config_file", None)
    if str(path) not in getattr(manager, "_missed_files", ()):
        return False
    require_loadable(path)
    if getattr(manager, "_set_paths", None):
        manager._sync_cache_timestamp = None
        raise ConfigFileUnloadableError(path, REPAIRED_SINCE_LOAD)
    try:
        manager.reload()
    except ValueError as e:  # the settings file; the loader's message holds its full path
        logger.error("Not writing, the configuration cannot be loaded: %s", e)
        raise ConfigFileUnloadableError(manager.settings_file) from e
    return True


@contextmanager
def restored_on_failure(path: Path) -> Iterator[None]:
    """Put *path* back as it is now if the block changed it and failed, or remove it if it is new (#23738).

    The caller holds the file's lock. A failed restore is logged, and the block's own error is raised.
    """
    previous = path.read_bytes() if path.exists() else None
    try:
        yield
    except BaseException:
        try:
            if previous is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or path.read_bytes() != previous:
                write_atomically(path, previous.decode("utf-8"))
        except (OSError, UnicodeDecodeError) as e:
            logger.error("Could not restore %s after a failed save: %s", path.name, e)
        raise


class SyncOperationsMixin:
    """Mixin providing synchronous config operations"""

    def _get_sync_lock(self):
        """Get or create the synchronous lock.

        Reentrant: a reload reaches config readers on the same thread
        (defaults -> network_constants -> registry -> redis -> service
        registry -> ``get``), so a plain Lock deadlocks itself (#18661).
        """
        if self._sync_lock is None:
            with _LOCK_CREATION:  # two threads that both find None must share one lock (#18670)
                if self._sync_lock is None:
                    self._sync_lock = threading.RLock()
        return self._sync_lock

    def _refresh_if_stale(self) -> None:
        """Reload when the cache is stale, unless a reload is already running.

        A reader re-entered from inside a reload sees the config being
        replaced; reloading again there would recurse without end (#18661).
        """
        if self._sync_reloading:
            return
        if self._should_refresh_sync_cache():
            self._reload_guarded()

    def _reload_guarded(self) -> None:
        """Reload with the re-entry flag set for the duration (#18661)."""
        self._sync_reloading = True
        try:
            self._reload_config()
        finally:
            self._sync_reloading = False

    def _should_refresh_sync_cache(self) -> bool:
        """Check if synchronous cache should be refreshed"""
        if self._sync_cache_timestamp is None:
            return True
        return (time.time() - self._sync_cache_timestamp) > self.CACHE_DURATION

    def get(self, key: str, default: Any = None) -> Any:
        """Get configuration value by key (synchronous)"""
        with self._get_sync_lock():
            self._refresh_if_stale()
            return self._config.get(key, default)

    def get_nested(self, path: str | Sequence[str], default: Any = None) -> Any:
        """Get a nested config value (synchronous); *path* as in :meth:`set_nested`."""
        with self._get_sync_lock():
            self._refresh_if_stale()

            keys = path.split(".") if isinstance(path, str) else path
            current = self._config

            try:
                for key in keys:
                    current = current[key]
                return current
            except (KeyError, TypeError):
                return default

    def get_nested_loaded(self, path: str, default: Any = None) -> Any:
        """:meth:`get_nested` over the configuration already in memory: never reloads, so never touches disk.

        For a per-request hot path such as the egress check (#23502), where a stale-cache reload would block the
        event loop. The value is at most one reload old; :meth:`get_nested` callers refresh it as before.
        """
        with self._get_sync_lock():
            current = self._config
            try:
                for key in path.split("."):
                    current = current[key]
                return current
            except (KeyError, TypeError):
                return default

    def get_nested_copy(self, path: str | Sequence[str], default: Any = None) -> Any:
        """:meth:`get_nested` as a copy the caller may edit without changing the live configuration."""
        with self._get_sync_lock():
            return deepcopy(self.get_nested(path, default))

    def set(self, key: str, value: Any) -> None:
        """Set a top-level configuration value (synchronous).

        A dotted key is refused: it would be stored flat, where no nested read finds it (#23728).
        """
        if "." in key:
            raise ValueError(f"'{key}' is a path, not a top-level key: use set_nested")
        with self._get_sync_lock():
            self._config[key] = value
            self._note_set((key,))

    def set_nested(self, path: str | Sequence[str], value: Any) -> None:
        """Set a nested configuration value (synchronous).

        *path* is dot notation, or the keys themselves where one is a name that may hold a dot (#23759).
        """
        with self._get_sync_lock():
            keys = path.split(".") if isinstance(path, str) else list(path)
            current = self._config

            for key in keys[:-1]:
                if key not in current:
                    current[key] = {}
                current = current[key]

            current[keys[-1]] = value
            self._note_set(tuple(keys))

    def _note_set(self, path: tuple) -> None:
        """Remember that this process set *path*, so a save keeps it whatever the file says."""
        self.__dict__.setdefault("_set_paths", set()).add(path)

    def note_submitted(self, path: str, changes: Dict[str, Any]) -> None:
        """Record every leaf of *changes*, submitted under *path*, as set.

        A submitted value is then written even when it equals a stale cached one; its siblings are not.
        """
        with self._get_sync_lock():
            for leaf in leaf_paths(changes, tuple(path.split("."))):
                self._note_set(leaf)

    def _remember_loaded_state(self) -> None:
        """What this copy holds now: the next save writes only what differs from it, or was set."""
        self._loaded = deepcopy(self._config)
        self._set_paths = set()

    @contextmanager
    def settings_write(self) -> Iterator[None]:
        """Hold the settings file lock, then the sync lock, so a set and its save are one step (#18233).

        Without it a stale-cache reload between the two replaces the config and the set value is lost.
        Both locks are re-entrant on one thread. File lock first, as in :meth:`save_config_to_yaml` (#18482).
        When the block fails, the config and the record of what was set are the objects they were before, never
        touched, so a later save of something else cannot write what failed here.
        """
        with exclusive_file_lock(self.settings_file), self._get_sync_lock():
            before = (self._config, getattr(self, "_set_paths", set()), getattr(self, "_loaded", {}))
            missed = getattr(self, "_missed_files", frozenset())  # goes with the config it describes
            # The block works on a copy: whoever holds a section of the config (the auth middleware does)
            # never sees a value that then fails to save (#23755).
            self._config, self._set_paths, self._loaded = deepcopy(before)
            try:
                yield
            except BaseException:
                self._config, self._set_paths, self._loaded = before
                self._missed_files = missed
                self._sync_cache_timestamp = None  # read the file again, whatever the block reloaded
                raise

    def save_settings(self) -> None:
        """Write what was set or changed here into settings.json (synchronous, thread-safe).

        Everything else in the file stays as it is, and values the environment or config.yaml supplied
        are not copied into it (#18233).
        """
        with self.settings_write():
            try:
                loaded = getattr(self, "_loaded", {})
                chosen = getattr(self, "_set_paths", set())
                save_changes(self.settings_file, loaded, self._config, chosen, base_file=self.base_config_file)
                self._remember_loaded_state()

                # Clear cache to force fresh load on next access
                self._sync_cache_timestamp = None
                logger.info("Settings saved to %s and cache cleared", self.settings_file)
            except Exception as e:
                logger.error("Failed to save settings: %s", e)
                raise

    def save_config_to_yaml(self) -> None:
        """Save configuration to config.yaml file (synchronous, thread-safe)"""
        # File lock before the sync lock: ConfigService takes them in this order too (#18482)
        with exclusive_file_lock(self.base_config_file), self._get_sync_lock():
            try:
                require_loadable(self.base_config_file)  # memory must not replace a broken file (#23738)
                reload_if_repaired(self)  # nor defaults a repaired one
                # Only what was set or changed here goes into what the file holds: the merged configuration carries
                # environment, default and settings.json values, which must not be stored (#23716)
                loaded, chosen = getattr(self, "_loaded", {}), getattr(self, "_set_paths", set())
                content = file_with_changes(self.base_config_file, loaded, self._config, chosen)
                refuse_yaml_credential_loss(self.base_config_file, content)

                # Temp file + atomic replace: a reader in another process never sees a truncated file (#18482)
                write_atomically(self.base_config_file, yaml.dump(content, default_flow_style=False, indent=2))

                # Clear cache to force fresh load on next access
                self._sync_cache_timestamp = None
                logger.info(
                    "Configuration saved to %s and cache cleared",
                    self.base_config_file,
                )
            except Exception as e:
                logger.error("Failed to save YAML configuration: %s", e)
                raise

    def reload(self) -> None:
        """Reload configuration from files (synchronous)"""
        with self._get_sync_lock():
            self._reload_guarded()

    def to_dict(self) -> Dict[str, Any]:
        """The complete configuration, as a copy the caller may edit without changing the live one."""
        with self._get_sync_lock():
            self._refresh_if_stale()
            return deepcopy(self._config)
