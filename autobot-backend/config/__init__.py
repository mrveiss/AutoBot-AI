#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unified Configuration Package

Modularized config system split from unified_config_manager.py (Issues #286, #290).

Architecture:
- settings.py: Pydantic settings model
- defaults.py: Default config generation
- loader.py: Config loading and merging
- sync_ops.py: Synchronous operations
- async_ops.py: Asynchronous operations
- model_config.py: LLM/model management
- service_config.py: Service/host/port configuration
- timeout_config.py: Timeout management
- file_watcher.py: File watching and callbacks
- validation.py: Config validation
- manager.py: Core manager class (composition of mixins)

Note: Uses lazy imports via __getattr__ to avoid circular import with NetworkConstants.
    Cycle: network_constants → ConfigRegistry → src.config.__init__ → manager → network_constants

    Issue #1882: model_constants previously imported ConfigRegistry at module level AND
    called ConfigRegistry.get() in class/dataclass body (executed at import time), creating
    a second cycle: manager → loader → defaults → model_constants → config.registry.
    Fixed by removing the module-level ConfigRegistry import from model_constants and
    making ConfigRegistry calls in ModelConstants.get_ollama_url() lazy (inside the method).
"""

import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator

# No public ``config`` here (#21570): it was the SSOT proxy, which has no manager methods, and callers
# took it for ``config_manager``. Import the SSOT settings from ``autobot_shared.ssot_config`` and the
# runtime settings as ``from config import config_manager``.
from config.manager_stub import ConfigNotReadyError, _ConfigStub, recording_builder, repair_loggers_if_due

# Use stdlib logging here to avoid circular import:
# constants → network_constants → autobot_shared/network_constants → config.registry →
# config/__init__ → get_logger → logging_manager → from config import config_manager (incomplete)
# GH#7765
logger = logging.getLogger(__name__)

# Type hints for IDE support without runtime import
if TYPE_CHECKING:
    from config.manager import ConfigManager, get_config_manager
    from config.settings import ConfigSettings

# Cache for lazily imported modules/objects
_lazy_cache: dict = {}
# Re-entry guards: True while _lazy_import_manager() runs (#1862), and while the manager is being built,
# also by a direct ``get_config_manager()`` (#23610). The first load can trigger imports that ask for
# "config_manager" again; building it again on that thread would wait forever for the singleton lock the
# thread holds. Every thread gets the stub meanwhile; a module that keeps it reaches the manager through
# it once built (config/manager_stub.py, #23781). Waiting is not an option: a thread that waited could
# hold a lock the build needs (each new logger asks for "config_manager" while it holds the logging
# lock). One that looked just before the build began can still wait like that.
_manager_initializing = False
_manager_building = False  # its own flag: written only under the singleton lock, so builds cannot mix it up


@contextmanager
def building_manager() -> Iterator[None]:
    """Answer ``config_manager`` with ``_ConfigStub`` while the manager is being built."""
    global _manager_building
    _manager_building = True
    try:
        with recording_builder():
            yield
    finally:
        _manager_building = False


def _lazy_import_manager():
    """Lazily import the manager module.

    Uses a re-entry guard (#1862) because ConfigManager() init can
    trigger imports that circle back to config.__getattr__. During
    re-entry, _get_cached_config_manager() returns _ConfigStub.
    """
    global _manager_initializing
    if "config_manager" in _lazy_cache:
        return _lazy_cache.get("manager", {})
    if _manager_initializing or _manager_building:
        # The names, without building: a KeyError here would hide them during a build (#23610).
        from config.manager import ConfigManager, get_config_manager

        return {"ConfigManager": ConfigManager, "get_config_manager": get_config_manager}
    _manager_initializing = True
    try:
        from config.manager import (
            ConfigManager,
            get_config_manager,
        )

        _lazy_cache["manager"] = {
            "ConfigManager": ConfigManager,
            "get_config_manager": get_config_manager,
        }
        _lazy_cache["config_manager"] = get_config_manager()
    finally:
        _manager_initializing = False
    return _lazy_cache.get("manager", {})


def _get_cached_config_manager():
    """Return cached config_manager, or a stand-in during init (#1862).

    During ConfigManager initialization, re-entrant calls to __getattr__
    arrive before config_manager is cached. The stand-in answers with defaults
    and forwards to the manager once there is one (#23781).
    """
    if "config_manager" not in _lazy_cache and not (_manager_initializing or _manager_building):
        _lazy_import_manager()
    # Still absent during the build, and when another thread started on it in between.
    if "config_manager" not in _lazy_cache:
        return _ConfigStub()
    repair_loggers_if_due()  # again here: the logging lock may have been busy after the build
    return _lazy_cache["config_manager"]


def _lazy_import_settings():
    """Lazily import the settings module."""
    if "settings" not in _lazy_cache:
        from config.settings import ConfigSettings

        _lazy_cache["settings"] = {
            "ConfigSettings": ConfigSettings,
        }
    return _lazy_cache["settings"]


def __getattr__(name: str):
    """Lazy attribute lookup for module-level imports."""
    # Manager-related attributes (canonical names)
    if name in ("ConfigManager", "get_config_manager"):
        return _lazy_import_manager()[name]

    if name == "config_manager":
        return _get_cached_config_manager()

    # Settings
    if name == "ConfigSettings":
        return _lazy_import_settings()[name]

    raise AttributeError(f"module 'src.config' has no attribute '{name}'")


# Convenience functions - use _get_cached_config_manager for re-entry safety (#1862)
def get_config_value(key: str, default=None):
    """Get configuration value"""
    return _get_cached_config_manager().get(key, default)


def get_config_section(section: str):
    """Get configuration section"""
    return _get_cached_config_manager().get_nested(section, {})


def get_llm_config():
    """Get LLM configuration"""
    return _get_cached_config_manager().get_llm_config()


def get_redis_config():
    """Get Redis configuration.

    Issue #12748: pure pass-through to the cached manager's
    get_redis_config() (canonical: config.service_config.
    ServiceConfigMixin.get_redis_config()), or _ConfigStub during
    circular-import re-entry. Not a fork; already converged by delegation.
    """
    return _get_cached_config_manager().get_redis_config()


def reload_config_files():
    """Reload the file-backed ConfigManager (not the SSOT settings: see autobot_shared.ssot_config.reload_config)."""
    _get_cached_config_manager().reload()


def validate_config():
    """Validate configuration and return status"""
    return _get_cached_config_manager().validate_config()


# Async convenience functions
async def get_config_manager_async():
    """Get async config manager instance"""
    return _get_cached_config_manager()


async def load_config_async(config_type: str = "main"):
    """Load configuration asynchronously"""
    return await _get_cached_config_manager().load_config_async(config_type)


async def save_config_async(config_type: str, data):
    """Save configuration asynchronously"""
    await _get_cached_config_manager().save_config_async(config_type, data)


async def get_config_value_async(config_type: str, key: str, default=None):
    """Get configuration value asynchronously"""
    return await _get_cached_config_manager().get_config_value_async(config_type, key, default)


async def set_config_value_async(config_type: str, key: str, value):
    """Set configuration value asynchronously"""
    await _get_cached_config_manager().set_config_value_async(config_type, key, value)


# Export all public symbols
__all__ = [
    # Core manager
    "ConfigManager",
    "config_manager",
    "get_config_manager",
    "ConfigNotReadyError",
    # Settings
    "ConfigSettings",
    # Convenience functions
    "get_config_value",
    "get_config_section",
    "get_llm_config",
    "get_redis_config",
    "reload_config_files",
    "validate_config",
    # Async convenience functions
    "get_config_manager_async",
    "load_config_async",
    "save_config_async",
    "get_config_value_async",
    "set_config_value_async",
    # Constants
]
