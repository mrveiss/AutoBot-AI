#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Asynchronous operations for unified config manager.
"""

import asyncio
import copy
import json
import logging  # stdlib: avoids deadlock — config is on the logging-manager init path (GH#7765 pattern)
from pathlib import Path
from typing import Any, Dict

import aiofiles
import yaml

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from autobot_shared.retry_mechanism import RetryPolicy, RetryStrategy, with_retry
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, MatchPolicy, is_credential_entry
from config.config_removal import ConfigRemovalRefused, refuse_credential_loss
from config.loader import (
    REPAIRED_SINCE_LOAD,
    ConfigFileUnloadableError,
    deep_merge,
    require_loadable,
)
from config.settings_merge import (
    apply_changes,
    leaf_paths,
    refuse_settings_credential_loss,
    replace_chosen,
)
from config.sync_ops import reload_if_repaired

logger = logging.getLogger(__name__)

# Module-level constants for O(1) lookups (Issue #326)
YAML_FILE_EXTENSIONS = {".yaml", ".yml"}

# Issue #380: Module-level tuple for container type checks
_CONTAINER_TYPES = (dict, list)


class AsyncOperationsMixin:
    """Mixin providing asynchronous config operations"""

    # Class-level lock for safe async lock initialization (Issue #378)
    _lock_init_lock = asyncio.Lock()

    async def _get_async_lock(self):
        """Get async lock, creating if needed.

        Issue #378: Uses double-checked locking pattern to prevent race condition
        when multiple coroutines try to create the lock simultaneously.
        """
        if self._async_lock is None:
            async with AsyncOperationsMixin._lock_init_lock:
                # Double-check after acquiring lock
                if self._async_lock is None:
                    self._async_lock = asyncio.Lock()
        return self._async_lock

    def _filter_sensitive_data(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Filter sensitive data before caching to Redis.
        Redacts passwords, credentials, API keys, and other secrets.
        """
        filtered = copy.deepcopy(data)

        def redact_sensitive_fields(obj: Any, path: str = "") -> Any:
            """Recursively redact sensitive fields"""
            if isinstance(obj, dict):
                for key, value in obj.items():
                    current_path = f"{path}.{key}" if path else key

                    # The canonical credential vocabulary (#18169), not a private list
                    if is_credential_entry(key, value, MatchPolicy.CONFIG_VALUE):
                        obj[key] = REDACTED_PLACEHOLDER  # the one value placeholder (#19337)
                        logger.debug("Redacted sensitive field: %s", current_path)
                    elif isinstance(value, _CONTAINER_TYPES):  # Issue #380
                        obj[key] = redact_sensitive_fields(value, current_path)

            elif isinstance(obj, list):
                return [redact_sensitive_fields(item, f"{path}[{i}]") for i, item in enumerate(obj)]

            return obj

        return redact_sensitive_fields(filtered)

    def _get_redis_cache_key(self, config_type: str) -> str:
        """Get Redis cache key for config type"""
        return f"{self.settings.redis_key_prefix}{config_type}"

    async def _load_from_redis_cache(self, config_type: str) -> Dict[str, Any] | None:
        """Load config from Redis cache"""
        if not self.settings.use_redis_cache:
            return None

        try:
            from autobot_shared.redis_client import get_async_redis_client
            from autobot_shared.redis_utils import decode_redis_value

            cache_key = self._get_redis_cache_key(config_type)
            redis_client = await get_async_redis_client(database="main")

            if redis_client:
                cached_data = await redis_client.get(cache_key)
                if cached_data:
                    data = json.loads(decode_redis_value(cached_data))
                    logger.debug("Loaded %s config from Redis cache", config_type)
                    return data

        except Exception as e:
            logger.debug("Failed to load %s from Redis cache: %s", config_type, e)

        return None

    async def _save_to_redis_cache(self, config_type: str, data: Dict[str, Any]) -> None:
        """Save config to Redis cache (with sensitive data filtering)"""
        if not self.settings.use_redis_cache:
            return

        try:
            from autobot_shared.redis_client import get_async_redis_client

            # Filter sensitive data before caching
            filtered_data = self._filter_sensitive_data(data)

            cache_key = self._get_redis_cache_key(config_type)
            redis_client = await get_async_redis_client(database="main")

            if redis_client:
                await redis_client.set(
                    cache_key,
                    json.dumps(filtered_data, default=str),
                    ex=self.settings.config_cache_ttl,
                )
                logger.debug(
                    "Saved %s config to Redis cache (sensitive data filtered)",
                    config_type,
                )

        except Exception as e:
            logger.debug("Failed to save %s to Redis cache: %s", config_type, e)

    @with_retry(RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=5.0, strategy=RetryStrategy.EXPONENTIAL_BACKOFF))
    async def _read_file_async(self, file_path: Path) -> Dict[str, Any] | None:
        """Read config file asynchronously with retry"""
        # Issue #358 - avoid blocking
        if not await asyncio.to_thread(file_path.exists):
            return None

        try:
            async with aiofiles.open(file_path, "r", encoding="utf-8") as file:
                content = await file.read()

                if file_path.suffix.lower() == ".json":
                    return json.loads(content)
                elif file_path.suffix.lower() in YAML_FILE_EXTENSIONS:  # O(1) lookup (Issue #326)
                    return yaml.safe_load(content)
                else:
                    return json.loads(content)

        except OSError as e:
            logger.error("Failed to read config file %s: %s", file_path, e)
            raise
        except Exception as e:
            logger.error("Failed to parse config file %s: %s", file_path, e)
            raise

    @with_retry(RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=5.0, strategy=RetryStrategy.EXPONENTIAL_BACKOFF))
    async def _write_file_async(
        self,
        file_path: Path,
        data: Dict[str, Any],
        view: Dict[str, Any] | None,
        chosen: set,
        missed: frozenset,
        replaced: tuple,
    ) -> Dict[str, Any]:
        """Write config file asynchronously with retry: temp file + atomic replace under the sidecar lock (#18482)

        Returns what was written.
        """
        try:
            # Issue #358 - blocking file work off the event loop
            return await asyncio.to_thread(self._replace_file_locked, file_path, data, view, chosen, missed, replaced)
        except (ConfigFileUnloadableError, ConfigRemovalRefused):
            raise  # logged or answered by its own handler, and not a serialization failure
        except OSError as e:
            logger.error("Failed to write config file %s: %s", file_path, e)
            raise
        except Exception as e:
            logger.error("Failed to serialize config for %s: %s", file_path, e)
            raise

    def _replace_file_locked(
        self,
        file_path: Path,
        data: Dict[str, Any],
        view: Dict[str, Any] | None,
        chosen: set,
        missed: frozenset,
        replaced: tuple,
    ) -> Dict[str, Any]:
        """Replace ``file_path`` so a reader in another process never sees a truncated file.

        With a *view*, only what *data* changes against it (and the *chosen* paths) goes into what the file holds
        (#23716); without one, *data* is the whole file. *replaced* is a path set by name, whose value takes the
        place of what was there.
        """
        with exclusive_file_lock(file_path):
            held = require_loadable(file_path)  # memory must not replace a broken file (#23738)
            if str(file_path) in missed:  # nor what was built without it a repaired one
                raise ConfigFileUnloadableError(file_path, REPAIRED_SINCE_LOAD)
            before = copy.deepcopy(held)
            if view is not None:
                apply_changes(held, view, deep_merge(view, data), chosen)
            if replaced:
                replace_chosen(
                    held if view is not None else data, before, data, before if view is None else view, replaced
                )
            if view is not None:
                data = held
            if file_path == self.settings_file:  # no save or set-by-name loses a stored credential (#23908)
                refuse_settings_credential_loss(self.base_config_file, before, data)
            else:
                refuse_credential_loss(before, data)
            if file_path.suffix.lower() in YAML_FILE_EXTENSIONS:  # O(1) lookup (Issue #326)
                write_atomically(file_path, yaml.dump(data, default_flow_style=False))
            else:
                write_atomically(file_path, json.dumps(data, indent=2, ensure_ascii=False))
            return data

    def _fresh_config_copy(self) -> Dict[str, Any]:
        """The main config, reloaded when stale: a copy, so a caller's edit never reaches the live one.

        Same lock and re-entry guard as the sync readers (#18661). It can wait for a reload, so off the loop (#18670).
        """
        with self._get_sync_lock():
            self._refresh_if_stale()
            return copy.deepcopy(self._config)

    def _loaded_view(self) -> tuple[Dict[str, Any], frozenset]:
        """A copy of the loaded config and the files it was loaded without, both of one moment; off the loop too."""
        with self._get_sync_lock():
            return copy.deepcopy(self._config), getattr(self, "_missed_files", frozenset())

    async def load_config_async(self, config_type: str = "main", use_cache: bool = True) -> Dict[str, Any]:
        """Load configuration asynchronously with Redis caching"""
        async with await self._get_async_lock():
            # For main config, return current config
            if config_type == "main":
                return await asyncio.to_thread(self._fresh_config_copy)

            # Try Redis cache first for other config types
            if use_cache:
                redis_data = await self._load_from_redis_cache(config_type)
                if redis_data:
                    return redis_data

            # For other config types, use file-based loading
            if config_type == "settings":
                file_path = self.settings_file
            else:
                file_path = self.config_dir / f"{config_type}.json"

            file_data = await self._read_file_async(file_path)

            # Save to Redis cache if loaded from file
            if file_data and use_cache:
                await self._save_to_redis_cache(config_type, file_data)

            return file_data or {}

    async def save_config_async(
        self, config_type: str, data: Dict[str, Any], *, chosen: set = frozenset(), replaced: tuple = ()
    ) -> None:
        """Save configuration asynchronously with Redis caching.

        For ``main`` and ``settings`` only what *data* changes against the loaded configuration, and the *chosen*
        paths, is stored; a key *data* leaves out stays, except under the *replaced* path. Other config types are
        replaced whole.
        """
        async with await self._get_async_lock():
            # Filter out prompts
            filtered_data = copy.deepcopy(data)
            if "prompts" in filtered_data:
                logger.info("Removing prompts section from async %s save", config_type)
                del filtered_data["prompts"]

            # Determine file path
            if config_type == "main":
                file_path = self.base_config_file
            elif config_type == "settings":
                file_path = self.settings_file
            else:
                file_path = self.config_dir / f"{config_type}.json"

            # What was loaded and missed at this moment: the caller's data was built from it
            missed = getattr(self, "_missed_files", frozenset())
            view = None
            if config_type in ("main", "settings"):
                view, missed_since = await asyncio.to_thread(self._loaded_view)
                missed |= missed_since  # not instead: a reload during the wait may have repaired the file (#23738)
            try:
                written = await self._write_file_async(file_path, filtered_data, view, chosen, missed, replaced)
            except ConfigFileUnloadableError:
                if str(file_path) in getattr(self, "_missed_files", ()):
                    self._sync_cache_timestamp = None  # the next read loads the file again
                raise

            # Read the files again: what is live is the merge of them, not the caller's data
            if view is not None:
                await asyncio.to_thread(self.reload)

            # Save to Redis cache
            await self._save_to_redis_cache(config_type, written)

            logger.info("Saved %s config asynchronously", config_type)

    async def get_config_value_async(self, config_type: str, key: str, default: Any = None) -> Any:
        """Get specific config value asynchronously with dot notation support"""
        config = await self.load_config_async(config_type)

        keys = key.split(".")
        value = config

        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default

        return value

    async def set_config_value_async(self, config_type: str, key: str, value: Any) -> None:
        """Set specific config value asynchronously with dot notation support.

        A mapping replaces the one at *key*: a key left out is removed from the file. A stored credential is not:
        a mapping or value that would drop or empty one raises ``ConfigRemovalRefused`` and writes nothing (#17038).
        """
        layer = {"main": self.base_config_file, "settings": self.settings_file}.get(config_type)
        if layer is not None:
            await asyncio.to_thread(reload_if_repaired, self, layer)  # build on a repaired file (#23738)
            await asyncio.to_thread(require_loadable, layer)  # a file broken since the load is named
        # From the file: the Redis copy has its secrets redacted, and may be older than the file.
        loaded = await self.load_config_async(config_type, use_cache=False)
        config = copy.deepcopy(loaded)  # a refused save changes nothing live

        keys = key.split(".")
        current = config

        for k in keys[:-1]:
            if k not in current or not isinstance(current[k], dict):
                current[k] = {}
            current = current[k]

        current[keys[-1]] = value
        chosen = leaf_paths({keys[-1]: value}, tuple(keys[:-1]))  # a scalar is stored even if it equals a default
        await self.save_config_async(config_type, config, chosen=chosen, replaced=tuple(keys))

    async def close(self) -> None:
        """Clean up async resources"""
        # Stop all file watchers
        for config_type in list(self._file_watchers.keys()):
            await self.stop_file_watcher(config_type)

        # Clear caches
        self._config.clear()
        self._cache_timestamps.clear()
        self._callbacks.clear()

        logger.info("Unified config manager closed")
