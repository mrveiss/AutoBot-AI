# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Centralized configuration service for backend API.
Eliminates duplication across settings.py, llm.py, and redis.py

SSOT Migration (Issue #602):
    This service now integrates with the SSOT configuration system.
    Network constants and other values are sourced from ssot_config.py.

UPDATED: Now uses config_manager for consistent model selection
"""

import copy
from typing import Dict, Iterable, Optional

import yaml

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from autobot_shared.logging_manager import get_logger
from autobot_shared.settings_version import compute_settings_version, ensure_version_matches

# SSOT Migration (Issue #602): Import SSOT config as primary source
from autobot_shared.ssot_config import get_config as get_ssot_config
from autobot_shared.ssot_constants import RetryConfig

# Legacy import for backward compatibility - these now read from SSOT
from constants.network_constants import NetworkConstants
from services.config_merge import changed_values, edited_payload, merge_into_persisted, read_fresh, with_section_edits
from services.config_repair_check import RepairCheck
from services.config_save_normalize import normalize_logging_for_save
from services.config_write_lock import CONFIG_WRITE_LOCK, locked_config_write
from type_defs.common import Metadata

# Get SSOT config
_ssot = get_ssot_config()

# Extract constants from SSOT (with fallback to NetworkConstants for safety)
BACKEND_HOST_IP = _ssot.vm.main if _ssot else NetworkConstants.MAIN_MACHINE_IP
BACKEND_PORT = _ssot.port.backend if _ssot else NetworkConstants.BACKEND_PORT
HTTP_PROTOCOL = "http"
REDIS_HOST_IP = _ssot.vm.redis if _ssot else NetworkConstants.REDIS_VM_IP
from config import config_manager
from config.loader import require_loadable
from config.sync_ops import reload_if_repaired

logger = get_logger(__name__)

# Issue #380: Module-level frozenset for LLM provider keys
_LLM_PROVIDER_KEYS = frozenset({"ollama", "local", "cloud"})

repair_check = RepairCheck()


def _apply_task_transport(current_config: Metadata, config_data: Metadata) -> None:
    """Put the Redis task transport fields of *config_data* into *current_config*."""
    transport = current_config.setdefault("task_transport", {})
    if "type" in config_data:
        transport["type"] = config_data["type"]

    redis_config = transport.setdefault("redis", {})
    if "host" in config_data:
        redis_config["host"] = config_data["host"]
    if "port" in config_data:
        redis_config["port"] = int(config_data["port"])
    if "channels" in config_data:
        redis_config["channels"] = config_data["channels"]
    if "priority" in config_data:
        redis_config["priority"] = int(config_data["priority"])


class ConfigService:
    """Centralized configuration management service"""

    _cached_config = None
    _cache_timestamp = None
    _cache_generation = None  # the manager's load count the cache was built from
    CACHE_DURATION = 30  # Cache for 30 seconds
    _config_write_lock = CONFIG_WRITE_LOCK  # Issue #481, #18478: see services/config_write_lock.py

    @staticmethod
    def _should_refresh_cache() -> bool:
        """Check if cache should be refreshed"""
        import time

        if ConfigService._cached_config is None:
            return True

        if ConfigService._cache_timestamp is None:
            return True

        if ConfigService._cache_generation != getattr(config_manager, "_load_generation", None):
            return True  # loaded again since, possibly from a repaired file (#23738)

        return (time.time() - ConfigService._cache_timestamp) > ConfigService.CACHE_DURATION

    @staticmethod
    def clear_cache() -> None:
        """Force clear the configuration cache"""
        ConfigService._cached_config = None
        ConfigService._cache_timestamp = None
        logger.info("Configuration cache cleared")

    @staticmethod
    def _get_nested_from_dict(data: dict, path: str, default=None):
        """Get nested value from dict by dot-separated path (Issue #372 - helper)."""
        keys = path.split(".")
        value = data
        for key in keys:
            if isinstance(value, dict) and key in value:
                value = value[key]
            else:
                return default
        return value

    @staticmethod
    def _build_backend_config(get, llm_config: Metadata) -> Metadata:
        """
        Build backend configuration section.

        SSOT Migration (Issue #602):
            Now uses SSOT config for default values.

        Issue #281: Extracted helper for backend config building.

        Args:
            get: Config getter function
            llm_config: LLM configuration dict

        Returns:
            Backend configuration dict
        """
        # Use SSOT for default backend URL
        default_api_endpoint = _ssot.backend_url if _ssot else f"{HTTP_PROTOCOL}://{BACKEND_HOST_IP}:{BACKEND_PORT}"
        default_port = _ssot.port.backend if _ssot else BACKEND_PORT

        # #10502/#18810: report the dial address (the SSOT host), never the listen address.
        # `backend.server_host` is a bind setting (AUTOBOT_BACKEND_BIND_HOST) and is not read here.
        configured_host = BACKEND_HOST_IP

        return {
            "api_endpoint": get("backend.api_endpoint", default_api_endpoint),
            "server_host": configured_host,
            "server_port": get("backend.server_port", default_port),
            "chat_data_dir": get("backend.chat_data_dir", "data/chats"),
            "chat_history_file": get("backend.chat_history_file", "data/chat_history.json"),
            "knowledge_base_db": get("backend.knowledge_base_db", "data/knowledge_base.db"),
            "reliability_stats_file": get("backend.reliability_stats_file", "data/reliability_stats.json"),
            "cors_origins": get("backend.cors_origins", []),
            "timeout": get("backend.timeout", 60),
            "max_retries": get("backend.max_retries", RetryConfig.DEFAULT_RETRIES),
            "streaming": get("backend.streaming", False),
            "llm": llm_config,
        }

    @staticmethod
    def _build_memory_config(get) -> Metadata:
        """
        Build memory configuration section.

        SSOT Migration (Issue #602):
            Redis host/port now sourced from SSOT config.

        Issue #281: Extracted helper for memory config building.

        Args:
            get: Config getter function

        Returns:
            Memory configuration dict
        """
        # Use SSOT for Redis defaults
        default_redis_host = _ssot.vm.redis if _ssot else REDIS_HOST_IP
        default_redis_port = _ssot.port.redis if _ssot else NetworkConstants.REDIS_PORT

        return {
            "long_term": {
                "enabled": get("memory.long_term.enabled", True),
                "retention_days": get("memory.long_term.retention_days", 30),
            },
            "short_term": {
                "enabled": get("memory.short_term.enabled", True),
                "duration_minutes": get("memory.short_term.duration_minutes", 30),
            },
            "vector_storage": {
                "enabled": get("memory.vector_storage.enabled", True),
                "update_frequency_days": get("memory.vector_storage.update_frequency_days", 7),
            },
            "chromadb": {
                "enabled": get("memory.chromadb.enabled", True),
                "path": get("memory.chromadb.path", "data/chromadb"),
                "collection_name": get("memory.chromadb.collection_name", "autobot_memory"),
            },
            "redis": {
                "enabled": get("memory.redis.enabled", False),
                "host": get("memory.redis.host", default_redis_host),
                "port": get("memory.redis.port", default_redis_port),
            },
        }

    @staticmethod
    def _build_ui_and_security_config(get) -> Metadata:
        """
        Build UI and security configuration sections.

        Issue #665: Extracted helper for UI/security config building.

        Args:
            get: Config getter function

        Returns:
            Dict with ui and security configuration sections
        """
        return {
            "ui": {
                "theme": get("ui.theme", "light"),
                "font_size": get("ui.font_size", "medium"),
                "language": get("ui.language", "en"),
                "animations": get("ui.animations", True),
                "developer_mode": get("ui.developer_mode", False),
            },
            "security": {
                "enable_encryption": get("security.enable_encryption", False),
                "session_timeout_minutes": get("security.session_timeout_minutes", 30),
            },
        }

    @staticmethod
    def _build_logging_config(get) -> Metadata:
        """
        Build logging configuration section.

        Issue #665: Extracted helper for logging config building.
        Issue #594: Match frontend LoggingSettings interface field names.

        Args:
            get: Config getter function

        Returns:
            Logging configuration dict
        """
        return {
            "level": get("logging.log_level", "info"),
            "log_levels": ["debug", "info", "warning", "error", "critical"],
            "console": get("logging.console", True),
            "file": get("logging.log_to_file", True),
            "max_file_size": get("logging.max_file_size", 10),
            "log_requests": get("logging.log_requests", False),
            "log_sql": get("logging.log_sql", False),
            "log_file_path": get("logging.log_file_path", "logs/autobot.log"),
        }

    @staticmethod
    def _build_other_config_sections(get) -> Metadata:
        """
        Build remaining configuration sections (knowledge_base, voice_interface, developer).

        Issue #665: Extracted helper for miscellaneous config building.

        Args:
            get: Config getter function

        Returns:
            Dict with knowledge_base, voice_interface, and developer config sections
        """
        return {
            "knowledge_base": {
                "enabled": get("knowledge_base.enabled", True),
                "update_frequency_days": get("knowledge_base.update_frequency_days", 7),
            },
            "voice_interface": {
                "enabled": get("voice_interface.enabled", False),
                "voice": get("voice_interface.voice", "default"),
                "speech_rate": get("voice_interface.speech_rate", 1.0),
            },
            "developer": {
                "enabled": get("developer.enabled", False),
                # Back-compat: fall back to the legacy ``enhanced_errors`` key for configs written before #10792.
                "detailed_errors": get("developer.detailed_errors", get("developer.enhanced_errors", True)),
                "endpoint_suggestions": get("developer.endpoint_suggestions", True),
                "debug_logging": get("developer.debug_logging", False),
            },
        }

    @staticmethod
    def _build_config_data(get, llm_config: Metadata) -> Metadata:
        """Helper for get_full_config. Ref: #1088.

        Assembles the full configuration dict from all section builders.

        Args:
            get: Config getter function
            llm_config: LLM configuration dict

        Returns:
            Complete configuration dict
        """
        ui_security = ConfigService._build_ui_and_security_config(get)
        other_sections = ConfigService._build_other_config_sections(get)
        return {
            "message_display": {
                "show_thoughts": get("message_display.show_thoughts", True),
                "show_json": get("message_display.show_json", False),
                "show_utility": get("message_display.show_utility", False),
                "show_planning": get("message_display.show_planning", True),
                "show_debug": get("message_display.show_debug", False),
            },
            "chat": {
                "auto_scroll": get("chat.auto_scroll", True),
                "max_messages": get("chat.max_messages", 100),
                "message_retention_days": get("chat.message_retention_days", 30),
            },
            "backend": ConfigService._build_backend_config(get, llm_config),
            "ui": ui_security["ui"],
            "security": ui_security["security"],
            "logging": ConfigService._build_logging_config(get),
            "knowledge_base": other_sections["knowledge_base"],
            "voice_interface": other_sections["voice_interface"],
            "memory": ConfigService._build_memory_config(get),
            "developer": other_sections["developer"],
        }

    @staticmethod
    def prepare_yaml_write() -> None:
        """Refuse a broken file, and load a repaired config.yaml, before content is built from memory (#23738).

        settings.json is checked too: the reload that follows a save raises for it, after the save is written.
        """
        with exclusive_file_lock(config_manager.base_config_file):
            require_loadable(config_manager.base_config_file)
            settings_file = getattr(config_manager, "settings_file", None)  # test doubles have none
            if settings_file is not None:
                require_loadable(settings_file)
            if reload_if_repaired(config_manager):
                ConfigService.clear_cache()

    @staticmethod
    def _load_repaired_config() -> None:
        """Before a read: load a repaired config.yaml, so what is read and may be saved back is not defaults."""
        if repair_check.load(config_manager):
            ConfigService.clear_cache()

    @staticmethod
    def get_full_config() -> Metadata:
        """
        Get complete application configuration.

        Issue #281: Refactored from 145 lines to use extracted helper methods.
        Issue #665: Further refactored to reduce from 103 lines to below 65 lines.
        Issue #1088: Extracted _build_config_data helper to reduce to <=65 lines.

        Returns:
            Complete configuration dictionary
        """
        import time

        ConfigService._load_repaired_config()
        if not ConfigService._should_refresh_cache():
            logger.debug("Returning cached configuration")
            return ConfigService._cached_config

        logger.debug("Refreshing configuration cache")

        try:
            generation = getattr(config_manager, "_load_generation", None)  # first: a reload in between rebuilds
            full_config = config_manager.to_dict()
            llm_config = config_manager.get_llm_config()

            def get(path, default=None):
                return ConfigService._get_nested_from_dict(full_config, path, default)

            config_data = ConfigService._build_config_data(get, llm_config)

            ConfigService._cached_config = config_data
            ConfigService._cache_timestamp = time.time()
            ConfigService._cache_generation = generation
            logger.debug(f"Configuration cached for {ConfigService.CACHE_DURATION} seconds")

            return config_data
        except Exception as e:
            logger.error("Error getting full config: %s", str(e))
            if ConfigService._cached_config is not None:
                logger.warning("Returning cached config due to refresh failure")
                return ConfigService._cached_config
            raise

    @staticmethod
    def get_llm_config() -> Metadata:
        """Get current LLM configuration using unified config system"""
        try:
            logger.info("UNIFIED CONFIG SERVICE: Getting LLM configuration")
            return config_manager.get_llm_config()
        except Exception as e:
            logger.error("Error getting LLM config: %s", str(e))
            raise

    @staticmethod
    def get_redis_config() -> Metadata:
        """
        Get current Redis task-transport configuration.

        SSOT Migration (Issue #602):
            Host and port now default to SSOT config values.

        Issue #12748: NOT a fork of config.service_config.ServiceConfigMixin.
        get_redis_config() (the canonical core connection config). This
        method resolves the "task_transport.redis" section — used by the
        redis-backed task queue/pubsub transport, keyed to db_tasks — a
        different scope/owner than the core cache/connection config (keyed
        to db_main), sharing only the method name. Consumed by
        GET/POST /api/redis/config (api/redis.py) for editing transport
        settings from the frontend. Intentionally left unconverged.
        """
        try:
            task_transport_config = config_manager.get("task_transport", {})
            redis_config = task_transport_config.get("redis", {})

            # Use SSOT for defaults
            default_host = _ssot.vm.redis if _ssot else REDIS_HOST_IP
            default_port = _ssot.port.redis if _ssot else NetworkConstants.REDIS_PORT

            return {
                "type": task_transport_config.get("type", "local"),
                "host": redis_config.get("host", default_host),
                "port": redis_config.get("port", default_port),
                "channels": redis_config.get("channels", {}),
                "priority": redis_config.get("priority", 10),
            }
        except Exception as e:
            logger.error("Error getting Redis config: %s", str(e))
            raise

    @staticmethod
    @locked_config_write
    def update_llm_config(config_data: Metadata) -> Dict[str, str]:
        """Update LLM configuration using unified config system"""
        try:
            logger.info("UNIFIED CONFIG SERVICE: Updating LLM configuration, keys: %s", sorted(config_data))

            # Handle Ollama model updates through unified config
            if "ollama" in config_data and "model" in config_data["ollama"]:
                model_name = config_data["ollama"]["model"]
                logger.info(f"UNIFIED CONFIG SERVICE: Updating Ollama model to: {model_name}")
                config_manager.update_llm_model(model_name)

            # Handle other LLM configuration updates
            if "local" in config_data and "selected_model" in config_data["local"]:
                model_name = config_data["local"]["selected_model"]
                logger.info(f"UNIFIED CONFIG SERVICE: Updating local model to: {model_name}")
                config_manager.update_llm_model(model_name)

            # Handle legacy format updates (Issue #380: use module-level frozenset).
            # update_llm_model above stays outside: it takes the YAML file lock, which comes before the sync lock.
            with config_manager.settings_write():
                for key, value in config_data.items():
                    if key not in _LLM_PROVIDER_KEYS:
                        config_manager.set_nested(("llm_config", key), value)  # a key may hold a dot (#23759)

                # Save all changes
                config_manager.save_settings()

            # Clear cache to force fresh load on next access
            ConfigService.clear_cache()

            logger.info("UNIFIED CONFIG SERVICE: LLM configuration updated successfully and cache cleared")
            return {
                "status": "success",
                "message": ("LLM configuration updated successfully using unified config system"),
            }
        except Exception as e:
            logger.error("Error updating LLM config: %s", str(e))
            raise

    @staticmethod
    @locked_config_write
    def update_redis_config(config_data: Metadata) -> Dict[str, str]:
        """Update Redis configuration"""
        try:
            with exclusive_file_lock(config_manager.base_config_file):
                view = read_fresh(ConfigService, ConfigService.get_redis_config)  # refuses a broken file first
                current_config = merge_into_persisted({})  # the file alone: no environment or default values (#23716)
                _apply_task_transport(current_config, changed_values(config_data, view))
                # Save updated config (the save path strips the prompts section)
                ConfigService._save_config_to_file(current_config)

            # Reload the global config manager
            config_manager.reload()

            logger.info("Updated Redis configuration, keys: %s", sorted(config_data))
            return {
                "status": "success",
                "message": "Redis configuration updated successfully",
            }
        except Exception as e:
            logger.error("Error updating Redis config: %s", str(e))
            raise

    @staticmethod
    def _keep_persisted_bind_host(config_data: Metadata) -> None:
        """A saved config must not persist the reported dial host as the bind setting (#18810).

        The stored value is read raw from ``config.yaml`` (the merged config carries the environment override)."""
        backend = config_data.get("backend")
        if not isinstance(backend, dict) or "server_host" not in backend:
            return
        path = config_manager.base_config_file
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None  # raw, not env-merged
        stored = ((raw or {}).get("backend") or {}).get("server_host")
        backend = {k: v for k, v in backend.items() if k != "server_host"}
        config_data["backend"] = {**backend, "server_host": stored} if stored is not None else backend

    @staticmethod
    def _ensure_current_version(expected_version: Optional[str], read_current) -> None:
        """Refuse a write whose ``If-Match`` token is not the config's current version (#18493).

        Called under the write lock, so no other writer in this process interleaves. The config is
        re-read from disk first: another worker's save changed the file, not this process's cache.
        """
        if expected_version is None:
            return
        config_manager.reload()
        ConfigService.clear_cache()
        ensure_version_matches(expected_version, compute_settings_version(read_current()))

    @staticmethod
    @locked_config_write
    def save_full_config(
        config_data: Metadata, expected_version: Optional[str] = None, *, merge: bool = True, chosen: Iterable = ()
    ) -> Dict[str, str]:
        """Save the config and reload: merged over the file (#19802), or replacing it if ``merge=False`` (rollback)."""
        try:
            with exclusive_file_lock(config_manager.base_config_file):
                ConfigService.prepare_yaml_write()  # before the raw reads below (#23738)
                ConfigService._ensure_current_version(expected_version, ConfigService.get_full_config)
                # Copy so the caller's dict is untouched; prompts are managed in prompts/, not here
                filtered_config = {k: v for k, v in config_data.items() if k != "prompts"}
                ConfigService._keep_persisted_bind_host(filtered_config)
                filtered_config = edited_payload(filtered_config, ConfigService, merge, chosen)
                if "logging" in filtered_config:  # Issue #594: frontend field names -> config format
                    filtered_config["logging"] = normalize_logging_for_save(filtered_config["logging"])
                ConfigService._save_config_to_file(merge_into_persisted(filtered_config) if merge else filtered_config)
            config_manager.reload()  # pick up the saved file
            ConfigService.clear_cache()
            logger.info("Full configuration saved and reloaded successfully (prompts excluded)")
            return {"status": "success", "message": "Configuration saved and reloaded successfully"}
        except Exception as e:
            logger.error("Error saving full config: %s", str(e))
            raise

    @staticmethod
    def get_backend_settings() -> Metadata:
        """Get backend-specific settings from config.yaml"""
        try:
            ConfigService._load_repaired_config()
            return config_manager.get("backend", {})
        except Exception as e:
            logger.error("Error loading backend settings: %s", str(e))
            raise

    @staticmethod
    @locked_config_write
    def update_backend_settings(backend_settings: Metadata, expected_version: Optional[str] = None) -> Dict[str, str]:
        """Update backend-specific settings in config.yaml (stale ``expected_version`` writes nothing, #18493)"""
        try:
            with exclusive_file_lock(config_manager.base_config_file):
                ConfigService.prepare_yaml_write()  # before the version check and to_dict (#23738)
                ConfigService._ensure_current_version(expected_version, ConfigService.get_backend_settings)
                view = read_fresh(ConfigService, ConfigService.get_backend_settings)
                current_config = with_section_edits("backend", backend_settings, view)  # edits only (#23716)
                ConfigService._save_config_to_file(current_config)  # the save path strips the prompts section
            config_manager.reload()
            ConfigService.clear_cache()  # force fresh load on next access
            logger.info("Updated backend settings in config.yaml")
            return {"status": "success", "message": "Backend settings updated successfully"}
        except Exception as e:
            logger.error("Error updating backend settings: %s", str(e))
            raise

    @staticmethod
    def _save_config_to_file(config: Metadata) -> None:
        """Save configuration to config.yaml: temp file, fsync, atomic replace, under the sidecar lock (#18482).

        A reader in another process sees the old file or the new one, never a truncated one.
        """
        # SAFETY NET: Always filter out prompts before saving (prompts are managed separately)
        filtered_config = copy.deepcopy(config)
        if "prompts" in filtered_config:
            logger.info(
                "SAFETY NET: Removing prompts section from config save - prompts are managed in prompts/ directory"
            )
            del filtered_config["prompts"]

        config_file_path = config_manager.base_config_file  # same dynamic path resolution as the config manager
        # Issue #481: thread lock for in-process writers; the sidecar file lock for other processes
        with ConfigService._config_write_lock, exclusive_file_lock(config_file_path):
            require_loadable(config_file_path)  # memory must not replace a broken file (#23738)
            write_atomically(config_file_path, yaml.dump(filtered_config, default_flow_style=False))
