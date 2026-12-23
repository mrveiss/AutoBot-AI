#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Synchronous operations for unified config manager.
"""

import json
import logging  # stdlib: avoids deadlock — config is on the logging-manager init path (GH#7765 pattern)
import time
from copy import deepcopy
from typing import Any, Dict

import yaml

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from config.settings_merge import merge_external, read_saved_settings

logger = logging.getLogger(__name__)


class SyncOperationsMixin:
    """Mixin providing synchronous config operations"""

    def _get_sync_lock(self):
        """Get or create the synchronous lock.

        Reentrant: a reload reaches config readers on the same thread
        (defaults -> network_constants -> registry -> redis -> service
        registry -> ``get``), so a plain Lock deadlocks itself (#18661).
        """
        if self._sync_lock is None:
            import threading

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

    def get_nested(self, path: str, default: Any = None) -> Any:
        """Get nested config value using dot notation (synchronous)"""
        with self._get_sync_lock():
            self._refresh_if_stale()

            keys = path.split(".")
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

    def set(self, key: str, value: Any) -> None:
        """Set a configuration value (synchronous)"""
        with self._get_sync_lock():
            self._config[key] = value
            self._note_set((key,))

    def set_nested(self, path: str, value: Any) -> None:
        """Set a nested configuration value using dot notation (synchronous)"""
        with self._get_sync_lock():
            keys = path.split(".")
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

    def _remember_saved_state(self, saved) -> None:
        """What the settings file read as, and what this copy held then: the base of the next save's merge."""
        self._saved_base = saved
        self._loaded = deepcopy(self._config)
        self._set_paths = set()

    def _apply_external_changes(self) -> None:
        """Take over what another process saved since this copy was loaded. Call under the file lock."""
        base = getattr(self, "_saved_base", None)
        saved = read_saved_settings(self.settings_file)
        if base is None or saved is None:
            return  # nothing to compare with: an unreadable file is not a file with everything removed
        merge_external(self._config, self._loaded, base, saved, getattr(self, "_set_paths", set()))

    def save_settings(self) -> None:
        """Save current configuration to settings.json (synchronous, thread-safe)"""
        # Same lock order as save_config_to_yaml: file lock before the sync lock (#18482)
        with exclusive_file_lock(self.settings_file), self._get_sync_lock():
            try:
                # Another process's saved changes come first, so this stale copy does not undo them
                self._apply_external_changes()
                # Filter out prompts before saving
                filtered_config = deepcopy(self._config)
                if "prompts" in filtered_config:
                    logger.info("Removing prompts section from settings save")
                    del filtered_config["prompts"]

                # Temp file + atomic replace: a reader in another process never sees a truncated file (#18482)
                write_atomically(self.settings_file, json.dumps(filtered_config, indent=2, ensure_ascii=False))
                self._remember_saved_state(filtered_config)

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
                # Filter out prompts and legacy fields before saving
                import copy

                filtered_config = copy.deepcopy(self._config)

                if "prompts" in filtered_config:
                    logger.info("Removing prompts section from YAML save")
                    del filtered_config["prompts"]

                # Temp file + atomic replace: a reader in another process never sees a truncated file (#18482)
                write_atomically(self.base_config_file, yaml.dump(filtered_config, default_flow_style=False, indent=2))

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
        """Return the complete configuration as a dictionary (synchronous)"""
        with self._get_sync_lock():
            self._refresh_if_stale()
            return self._config.copy()
